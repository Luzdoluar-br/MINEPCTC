"""Conversa com a personalidade (menção ou resposta ao bot), boas-vindas e despedida, lembretes e comandos de uso geral."""
from __future__ import annotations

import logging
import re
import time
from collections import defaultdict

import discord
from discord import app_commands
from discord.ext import commands, tasks

from . import util
from .banco import agora
from .util import NIVEL_GUARDIAO, SEM_MENCOES, exigir_nivel, responder

log = logging.getLogger("anubis.conversa")

COOLDOWN_S = 5.0
MAX_LEMBRETES = 5


def recorte(texto: str, id_bot: int) -> str:
    """Tira a menção ao bot do começo do texto."""
    return re.sub(rf"<@!?{id_bot}>", "", texto).strip()


class Conversa(commands.Cog):
    def __init__(self, bot) -> None:
        self.bot = bot
        self._ultimo: dict[int, float] = defaultdict(float)

    async def cog_load(self) -> None:
        self.lembretes.start()
        self.limpeza.start()

    async def cog_unload(self) -> None:
        self.lembretes.cancel()
        self.limpeza.cancel()

    # ------------------------------------------------------------------ conversa
    @commands.Cog.listener()
    async def on_message(self, msg: discord.Message) -> None:
        if msg.author.bot or msg.guild is None or self.bot.user is None:
            return
        chamou = self.bot.user in msg.mentions
        if not chamou and msg.reference and isinstance(msg.reference.resolved, discord.Message):
            chamou = msg.reference.resolved.author.id == self.bot.user.id
        if not chamou or msg.mention_everyone:
            return
        agora_m = time.monotonic()
        if agora_m - self._ultimo[msg.author.id] < COOLDOWN_S:
            return
        self._ultimo[msg.author.id] = agora_m
        if len(self._ultimo) > 2000:
            self._ultimo.pop(next(iter(self._ultimo)))
        self.bot.personalidade.recarregar_se_mudou()
        texto = recorte(msg.content, self.bot.user.id)
        try:
            async with msg.channel.typing():
                r = await self.bot.cerebro.responder(usuario_id=msg.author.id, nome=msg.author.display_name, canal_id=msg.channel.id, texto=texto)
            await msg.reply(r.texto or self.bot.personalidade.atual.escolher("desconhecida"), mention_author=False, allowed_mentions=SEM_MENCOES)
            if r.intencao in ("injecao", "crise"):
                await self.bot.banco.auditar(f"conversa:{r.intencao}", msg.author.id, msg.channel.id, "ok")
        except discord.HTTPException:
            log.warning("não consegui responder a uma menção")
        except Exception:
            log.exception("erro na conversa")
            try:
                await msg.reply(self.bot.personalidade.atual.escolher("erro"), mention_author=False, allowed_mentions=SEM_MENCOES)
            except discord.HTTPException:
                pass

    # ------------------------------------------------------------------ boas-vindas e despedida
    @commands.Cog.listener()
    async def on_member_join(self, membro: discord.Member) -> None:
        if membro.bot:
            return
        try:
            rid = await self.bot.banco.get_config_int("cargo_membro")
            role = membro.guild.get_role(rid) if rid else None
            if role is not None:
                try:
                    await membro.add_roles(role, reason="Boas-vindas")
                except discord.HTTPException:
                    log.warning("não consegui dar o cargo de membro (meu cargo precisa estar acima dele)")
            canal_id = await self.bot.banco.get_config_int("canal_boas_vindas")
            canal = membro.guild.get_channel(canal_id) if canal_id else None
            if isinstance(canal, discord.TextChannel):
                p = self.bot.personalidade.atual
                texto = p.escolher("boas_vindas", "neutro", nome=membro.mention, servidor=membro.guild.name)
                await canal.send(texto, allowed_mentions=discord.AllowedMentions(users=[membro]))
            await self.bot.banco.auditar("boas_vindas", membro.id, "", "ok")
        except Exception:
            log.exception("falha nas boas-vindas")

    @commands.Cog.listener()
    async def on_member_remove(self, membro: discord.Member) -> None:
        if membro.bot:
            return
        try:
            canal_id = await self.bot.banco.get_config_int("canal_adeus") or await self.bot.banco.get_config_int("canal_boas_vindas")
            canal = membro.guild.get_channel(canal_id) if canal_id else None
            if isinstance(canal, discord.TextChannel):
                await canal.send(self.bot.personalidade.atual.escolher("adeus", "neutro", nome=membro.display_name, servidor=membro.guild.name), allowed_mentions=SEM_MENCOES)
        except Exception:
            log.exception("falha na despedida")

    # ------------------------------------------------------------------ comandos
    @app_commands.command(name="sobre", description="Quem sou eu")
    async def sobre(self, inter: discord.Interaction) -> None:
        p = self.bot.personalidade.atual
        await responder(inter, p.escolher("sobre", "neutro", servidor=inter.guild.name if inter.guild else ""), ephemeral=False)

    @app_commands.command(name="esquecer", description="Apaga o que eu guardei da nossa conversa (sua memória e afinidade)")
    async def esquecer(self, inter: discord.Interaction) -> None:
        n = await self.bot.banco.memoria_apagar_de(inter.user.id)
        await self.bot.banco.auditar("esquecer", inter.user.id, "", "ok", f"{n} registros")
        await responder(inter, f"Pronto, apaguei o que eu guardava de você ({n} registros).")

    personalidade = app_commands.Group(name="personalidade", description="Cuida do jeito de falar do bot", guild_only=True)

    @personalidade.command(name="recarregar", description="Relê os arquivos de personalidade sem reiniciar")
    @exigir_nivel(NIVEL_GUARDIAO)
    async def recarregar(self, inter: discord.Interaction) -> None:
        if self.bot.personalidade.recarregar():
            await self.bot.banco.auditar("personalidade:recarregar", inter.user.id, "", "ok")
            return await responder(inter, "Personalidade recarregada.")
        problemas = "; ".join(self.bot.personalidade.ultimo_erro)[:600]
        await self.bot.banco.auditar("personalidade:recarregar", inter.user.id, "", "falha", problemas)
        await responder(inter, f"Os arquivos novos têm problema, mantive os antigos: {problemas}")

    @app_commands.command(name="enquete", description="Cria uma enquete rápida com reações")
    @app_commands.describe(pergunta="O que será votado", opcao1="Primeira opção", opcao2="Segunda opção", opcao3="Terceira (opcional)", opcao4="Quarta (opcional)")
    @app_commands.guild_only()
    async def enquete(self, inter: discord.Interaction, pergunta: app_commands.Range[str, 3, 200], opcao1: app_commands.Range[str, 1, 80], opcao2: app_commands.Range[str, 1, 80],
                      opcao3: app_commands.Range[str, 1, 80] | None = None, opcao4: app_commands.Range[str, 1, 80] | None = None) -> None:
        opcoes = [o for o in (opcao1, opcao2, opcao3, opcao4) if o]
        emojis = ["1️⃣", "2️⃣", "3️⃣", "4️⃣"]
        embed = discord.Embed(title=f"📊 {pergunta}", description="\n".join(f"{emojis[i]} {o}" for i, o in enumerate(opcoes)), colour=self.bot.personalidade.atual.cor)
        embed.set_footer(text=f"enquete de {inter.user.display_name}")
        await inter.response.send_message(embed=embed, allowed_mentions=SEM_MENCOES)
        msg = await inter.original_response()
        for i in range(len(opcoes)):
            try:
                await msg.add_reaction(emojis[i])
            except discord.HTTPException:
                break

    @app_commands.command(name="lembrete", description="Eu te aviso aqui depois de um tempo")
    @app_commands.describe(quando="Ex.: 10m, 2h, 1d", texto="Do que devo lembrar")
    @app_commands.guild_only()
    async def lembrete(self, inter: discord.Interaction, quando: str, texto: app_commands.Range[str, 3, 300]) -> None:
        s = util.parse_duracao(quando)
        if s is None or s < 60:
            return await responder(inter, "Tempo inválido. Use algo como `10m`, `2h` ou `1d` (mínimo 1 minuto, máximo 28 dias).")
        n = (await self.bot.banco.um("SELECT COUNT(*) AS n FROM lembretes WHERE usuario_id = ? AND enviado = 0", (str(inter.user.id),)))["n"]
        if n >= MAX_LEMBRETES:
            return await responder(inter, f"Você já tem {MAX_LEMBRETES} lembretes pendentes.")
        await self.bot.banco.executar("INSERT INTO lembretes (usuario_id, canal_id, texto, quando) VALUES (?, ?, ?, ?)", (str(inter.user.id), str(inter.channel_id), texto, agora() + s))
        await responder(inter, f"Anotado. Aviso aqui em {util.formatar_duracao(s)}.")

    # ------------------------------------------------------------------ tarefas
    @tasks.loop(seconds=30)
    async def lembretes(self) -> None:
        try:
            for r in await self.bot.banco.todos("SELECT * FROM lembretes WHERE enviado = 0 AND quando <= ? ORDER BY quando LIMIT 20", (agora(),)):
                await self.bot.banco.executar("UPDATE lembretes SET enviado = 1 WHERE id = ?", (r["id"],))
                canal = self.bot.get_channel(int(r["canal_id"]))
                if canal is not None:
                    try:
                        await canal.send(f"<@{r['usuario_id']}> lembrete: {r['texto']}", allowed_mentions=discord.AllowedMentions(users=[discord.Object(int(r["usuario_id"]))]))
                    except discord.HTTPException:
                        log.warning("não consegui enviar um lembrete")
        except Exception:
            log.exception("loop de lembretes")

    @lembretes.before_loop
    async def _esperar_lembretes(self) -> None:
        await self.bot.wait_until_ready()

    @tasks.loop(hours=6)
    async def limpeza(self) -> None:
        try:
            n = await self.bot.banco.memoria_limpar_antiga(14)
            if n:
                log.info("memória: %s registros antigos apagados", n)
        except Exception:
            log.exception("limpeza de memória")

    @limpeza.before_loop
    async def _esperar_limpeza(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot) -> None:
    await bot.add_cog(Conversa(bot))
