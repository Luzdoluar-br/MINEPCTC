"""Base comum dos bots: banco, personalidade, cérebro, cogs do núcleo e do projeto, sincronização, saúde, ponte e tratamento de erro.
Cada projeto sobe a SUA instância; nada aqui junta dois projetos."""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

from . import __version__, config as cfgmod, estrutura, saude
from .banco import Banco
from .cerebro import Cerebro, ProvedorAnthropic
from .config import Config
from .personalidade import PersonalidadeErro, Repositorio
from .ponte import ClientePonte, criar_rotas
from .util import enviar_log

log = logging.getLogger("anubis")
COGS_NUCLEO = ("nucleo.moderacao", "nucleo.suporte", "nucleo.conversa", "nucleo.comunidade", "nucleo.setup_servidor")


class MascaraSegredos(logging.Filter):
    """Nenhum token ou segredo chega ao log, mesmo por engano."""

    def __init__(self, segredos: list[str]):
        super().__init__()
        self._segredos = segredos

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg = cfgmod.mascarar(record.getMessage(), self._segredos)
            record.args = ()
            if record.exc_info:
                record.exc_text = cfgmod.mascarar(logging.Formatter().formatException(record.exc_info), self._segredos)
                record.exc_info = None
        except Exception:
            pass
        return True


class Arvore(app_commands.CommandTree):
    async def on_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        await interaction.client.erro_de_comando(interaction, error)  # type: ignore[attr-defined]


class AnubisBot(commands.Bot):
    def __init__(self, cfg: Config, meta: dict, raiz: Path, *, intents: discord.Intents):
        super().__init__(command_prefix=commands.when_mentioned, intents=intents, allowed_mentions=discord.AllowedMentions.none(), help_command=None, tree_cls=Arvore)
        self.cfg, self.meta, self.raiz = cfg, meta, raiz
        self.versao = str(meta.get("versao", __version__))
        self.banco = Banco(cfg.data_dir / f"{cfg.projeto}.db")
        self.personalidade = Repositorio(raiz / "personalidades" / meta["personalidade"])
        self.cerebro: Cerebro | None = None
        self.ponte: ClientePonte | None = None
        self.problemas_de_inicio: list[str] = []
        self.blueprint: dict | None = None
        self.inicio = time.monotonic()
        self._sessao: aiohttp.ClientSession | None = None
        self._runner = None
        self._avisou_inicio = False

    # ------------------------------------------------------------------ recursos
    def sessao(self) -> aiohttp.ClientSession:
        if self._sessao is None or self._sessao.closed:
            self._sessao = aiohttp.ClientSession()
        return self._sessao

    async def setup_hook(self) -> None:
        await self.banco.conectar()
        ia = ProvedorAnthropic(self.cfg.ia_chave, self.cfg.ia_modelo, self.sessao) if self.cfg.ia_ligada and self.cfg.ia_provedor == "anthropic" else None
        self.cerebro = Cerebro(self.banco, lambda: self.personalidade.atual, servidor=str(self.meta.get("servidor", "")), ia=ia)
        if self.cfg.ponte_ligada and self.cfg.projeto != "anubis":
            self.ponte = ClientePonte(self.cfg.anubis_url, self.cfg.projeto, self.cfg.anubis_segredo, self.versao, sessao=self.sessao)
        caminho_bp = self.raiz / "blueprint.json"
        if caminho_bp.exists():
            try:
                self.blueprint = estrutura.carregar_blueprint(caminho_bp)
            except (ValueError, OSError) as e:
                self.problemas_de_inicio.append(f"blueprint.json inválido ({type(e).__name__})")
        for modulo in (*COGS_NUCLEO, *self.meta.get("cogs_extras", [])):
            try:
                await self.load_extension(modulo)
            except Exception as e:  # um cog quebrado não derruba o bot, mas fica registrado
                log.exception("falha ao carregar %s", modulo)
                self.problemas_de_inicio.append(f"cog {modulo} não carregou ({type(e).__name__})")
        rotas = criar_rotas(self.banco, self.cfg.segredos_projetos) if self.cfg.projeto == "anubis" else None
        app = saude.criar_app({"projeto": self.cfg.projeto, "versao": self.versao}, pronto=self.is_ready, rotas=rotas)
        try:
            self._runner = await saude.iniciar(app, self.cfg.porta)
        except OSError as e:
            self.problemas_de_inicio.append(f"servidor de saúde não subiu ({type(e).__name__})")
        guild = discord.Object(self.cfg.guild_id)
        self.tree.copy_global_to(guild=guild)
        try:
            n = len(await self.tree.sync(guild=guild))
            log.info("%s comandos sincronizados", n)
        except discord.HTTPException as e:
            log.exception("falha ao sincronizar comandos")
            self.problemas_de_inicio.append(f"comandos não sincronizaram (HTTP {e.status})")
        if self.ponte is not None:
            self.batida.start()

    async def on_ready(self) -> None:
        log.info("%s no ar (%s servidores)", self.user, len(self.guilds))
        if not any(g.id == self.cfg.guild_id for g in self.guilds):
            self.problemas_de_inicio.append("o bot não está no servidor configurado (GUILD_ID)")
        if self._avisou_inicio:
            return
        self._avisou_inicio = True
        await self._vincular_estrutura()
        if self.ponte is not None:
            await self.ponte.evento("bot_online", "pronto")
        if self.problemas_de_inicio:
            await enviar_log(self, "⚠️ Problemas na inicialização", "\n".join(f"• {p}" for p in self.problemas_de_inicio), 0xE74C3C)
            if self.ponte is not None:
                await self.ponte.evento("erro_grave", "inicio", f"{len(self.problemas_de_inicio)} problemas")

    async def _vincular_estrutura(self) -> None:
        """Banco novo + servidor já montado: acha os canais e cargos do blueprint e grava os ids, sem criar nada. Assim o bot sai configurado sem /setup."""
        guild = self.get_guild(self.cfg.guild_id)
        if self.blueprint is None or guild is None:
            return
        try:
            if await self.banco.get_config("estrutura_hash") == estrutura.hash_blueprint(self.blueprint):
                return
            n = await estrutura.vincular(guild, self.blueprint, self.banco)
            await self.banco.set_config("estrutura_hash", estrutura.hash_blueprint(self.blueprint))
            log.info("estrutura vinculada: %s itens", n)
        except Exception:
            log.exception("não consegui vincular a estrutura do servidor")
            self.problemas_de_inicio.append("não consegui vincular canais e cargos (use /criarcanais aplicar)")

    @tasks.loop(seconds=60)
    async def batida(self) -> None:
        if self.ponte is not None and not self.is_closed():
            await self.ponte.heartbeat(int(self.latency * 1000) if self.latency == self.latency else 0, int(time.monotonic() - self.inicio))

    @batida.before_loop
    async def _antes_da_batida(self) -> None:
        await self.wait_until_ready()

    # ------------------------------------------------------------------ erros
    async def erro_de_comando(self, inter: discord.Interaction, erro: app_commands.AppCommandError) -> None:
        p = self.personalidade.atual
        if isinstance(erro, app_commands.CommandOnCooldown):  # vem antes: CommandOnCooldown também é um CheckFailure
            texto = f"Calma, tente de novo em {erro.retry_after:.0f}s."
        elif isinstance(erro, app_commands.CheckFailure):
            texto = p.escolher("sem_permissao") or "Você não tem permissão para isso."
        else:
            log.error("erro no comando %s", inter.command.qualified_name if inter.command else "?", exc_info=erro)
            await self.banco.auditar(f"erro:{inter.command.qualified_name if inter.command else '?'}", inter.user.id, "", "falha", type(erro).__name__)
            texto = p.escolher("erro") or "Algo deu errado do meu lado."
        try:
            if inter.response.is_done():
                await inter.followup.send(texto, ephemeral=True)
            else:
                await inter.response.send_message(texto, ephemeral=True)
        except discord.HTTPException:
            pass

    async def close(self) -> None:
        try:
            if self.ponte is not None:
                await asyncio.wait_for(self.ponte.evento("bot_offline", "desligando"), timeout=4)
        except Exception:
            pass
        if self._runner is not None:
            await self._runner.cleanup()
        if self._sessao is not None and not self._sessao.closed:
            await self._sessao.close()
        await self.banco.fechar()
        await super().close()


def configurar_log(cfg: Config) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(MascaraSegredos(cfg.segredos()))
    raiz = logging.getLogger()
    raiz.handlers[:] = [handler]
    raiz.setLevel(getattr(logging, cfg.log_level, logging.INFO))
    logging.getLogger("discord").setLevel(logging.WARNING)


def executar(raiz: str | Path) -> None:
    """Ponto de entrada de cada bot. Se o Discord recusar os intents privilegiados, sobe de novo sem eles e avisa."""
    raiz = Path(raiz)
    try:
        from dotenv import load_dotenv

        load_dotenv(raiz / ".env")
    except ImportError:
        pass
    try:
        cfg = cfgmod.carregar()
        meta = json.loads((raiz / "projeto.json").read_text(encoding="utf-8"))
        configurar_log(cfg)
        Repositorio(raiz / "personalidades" / meta["personalidade"])  # falha cedo se a personalidade estiver quebrada
    except (cfgmod.ConfigErro, PersonalidadeErro, OSError, KeyError, json.JSONDecodeError) as e:
        print(f"Não consegui iniciar: {cfgmod.mascarar(str(e), [])}", file=sys.stderr)
        raise SystemExit(2)
    for tentativa, privilegiados in enumerate((True, False)):
        intents = discord.Intents.default()
        intents.members = privilegiados
        intents.message_content = privilegiados
        bot = AnubisBot(cfg, meta, raiz, intents=intents)
        if not privilegiados:
            bot.problemas_de_inicio.append("intents privilegiados negados: ligue SERVER MEMBERS e MESSAGE CONTENT no Developer Portal (boas-vindas e leitura de mensagens ficam limitadas)")
        try:
            bot.run(cfg.token, log_handler=None)
            return
        except discord.PrivilegedIntentsRequired:
            log.error("intents privilegiados não estão ligados no Developer Portal; tentando sem eles")
        except discord.LoginFailure:
            log.error("token recusado pelo Discord (confira DISCORD_TOKEN)")
            raise SystemExit(3)
