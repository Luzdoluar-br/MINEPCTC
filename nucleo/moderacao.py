"""Moderação: avisar, silenciar, expulsar, banir, histórico, limpar e automod conservador. Hierarquia checada, tudo auditado."""
from __future__ import annotations

import logging
import time
from collections import defaultdict, deque
from datetime import timedelta

import discord
from discord import app_commands
from discord.ext import commands

from . import util
from .util import NIVEL_DONO, NIVEL_GUARDIAO, NIVEL_MODERADOR, enviar_log, exigir_nivel, explicar_erro_discord, responder

log = logging.getLogger("anubis.moderacao")

FLOOD_MSGS, FLOOD_JANELA_S, FLOOD_TIMEOUT_S = 7, 8.0, 300
MENCOES_MAX, MENCOES_TIMEOUT_S = 6, 600


def avaliar_flood(tempos: deque, agora: float, limite: int = FLOOD_MSGS, janela: float = FLOOD_JANELA_S) -> bool:
    """Registra o instante e diz se o autor passou do limite de mensagens na janela."""
    tempos.append(agora)
    while tempos and agora - tempos[0] > janela:
        tempos.popleft()
    return len(tempos) >= limite


def excesso_de_mencoes(mencionados: set[int], limite: int = MENCOES_MAX) -> bool:
    return len(mencionados) >= limite


class Moderacao(commands.Cog):
    def __init__(self, bot) -> None:
        self.bot = bot
        self._tempos: dict[int, deque] = defaultdict(deque)

    # ------------------------------------------------------------------ regras de hierarquia
    async def checar_alvo(self, inter: discord.Interaction, alvo: discord.Member | discord.User) -> str | None:
        """Texto do motivo para NÃO agir, ou None se pode."""
        if alvo.id == inter.user.id:
            return "Você não pode fazer isso consigo mesmo."
        if alvo.id == self.bot.user.id or alvo.bot:
            return "Não aplico isso em bots."
        if alvo.id in self.bot.cfg.dono_ids or alvo.id == getattr(inter.guild, "owner_id", None):
            return "Essa pessoa é dona do servidor e está protegida."
        if isinstance(alvo, discord.Member):
            autor_nivel = await util.nivel_do_membro(self.bot, inter.user)  # type: ignore[arg-type]
            if await util.nivel_do_membro(self.bot, alvo) >= autor_nivel:
                return "Essa pessoa tem o mesmo nível que o seu, ou acima."
            if inter.guild and inter.guild.me and alvo.top_role >= inter.guild.me.top_role:
                return "O cargo dela está acima do meu. Suba o meu cargo para eu conseguir agir."
        return None

    async def _registrar(self, inter: discord.Interaction, tipo: str, alvo: discord.abc.User, motivo: str, ate: int | None = None, extra: str = "") -> int:
        numero = await self.bot.banco.caso_criar(tipo, alvo.id, inter.user.id, motivo, ate)
        await self.bot.banco.auditar(f"mod:{tipo}", inter.user.id, alvo.id, "ok", f"caso {numero}: {motivo}"[:480])
        await enviar_log(self.bot, f"Caso #{numero} · {tipo}", f"Alvo: {alvo.mention} (`{alvo.id}`)\nPor: {inter.user.mention}\nMotivo: {motivo}\n{extra}".strip(), 0xE67E22)
        return numero

    async def _recusar(self, inter: discord.Interaction, acao: str, alvo: discord.abc.User, motivo: str) -> None:
        await self.bot.banco.auditar(f"mod:{acao}", inter.user.id, alvo.id, "negado", motivo[:480])
        await responder(inter, motivo)

    # ------------------------------------------------------------------ comandos
    @app_commands.command(name="avisar", description="Registra um aviso formal para um membro")
    @app_commands.describe(membro="Quem recebe o aviso", motivo="O que aconteceu")
    @app_commands.guild_only()
    @exigir_nivel(NIVEL_MODERADOR)
    async def avisar(self, inter: discord.Interaction, membro: discord.Member, motivo: app_commands.Range[str, 3, 400]) -> None:
        if (r := await self.checar_alvo(inter, membro)):
            return await self._recusar(inter, "avisar", membro, r)
        numero = await self._registrar(inter, "aviso", membro, motivo)
        try:
            await membro.send(f"Você recebeu um aviso em **{inter.guild.name}**.\nMotivo: {motivo}")  # type: ignore[union-attr]
            dm = ""
        except discord.HTTPException:
            dm = " (a DM dela está fechada, então ela não foi avisada no privado)"
        await responder(inter, f"Aviso registrado no caso #{numero}.{dm}")

    @app_commands.command(name="silenciar", description="Coloca um membro em timeout")
    @app_commands.describe(membro="Quem será silenciado", duracao="Ex.: 10m, 2h, 1d, 1h30m (de 10 s a 28 dias)", motivo="Motivo")
    @app_commands.guild_only()
    @exigir_nivel(NIVEL_MODERADOR)
    async def silenciar(self, inter: discord.Interaction, membro: discord.Member, duracao: str, motivo: app_commands.Range[str, 3, 400]) -> None:
        segundos = util.parse_duracao(duracao)
        if segundos is None:
            return await responder(inter, "Duração inválida. Use algo como `10m`, `2h`, `1d` ou `1h30m` (de 10 segundos a 28 dias).")
        if (r := await self.checar_alvo(inter, membro)):
            return await self._recusar(inter, "silenciar", membro, r)
        try:
            await membro.timeout(timedelta(seconds=segundos), reason=f"{inter.user} · {motivo}"[:480])
        except (discord.Forbidden, discord.HTTPException, discord.NotFound) as e:
            await self.bot.banco.auditar("mod:silenciar", inter.user.id, membro.id, "falha", type(e).__name__)
            return await responder(inter, explicar_erro_discord(e))
        numero = await self._registrar(inter, "silenciar", membro, motivo, int(time.time()) + segundos, f"Duração: {util.formatar_duracao(segundos)}")
        await responder(inter, f"{membro.mention} silenciado por {util.formatar_duracao(segundos)} (caso #{numero}).")

    @app_commands.command(name="dessilenciar", description="Tira o timeout de um membro")
    @app_commands.guild_only()
    @exigir_nivel(NIVEL_MODERADOR)
    async def dessilenciar(self, inter: discord.Interaction, membro: discord.Member) -> None:
        if not membro.is_timed_out():
            return await responder(inter, "Essa pessoa não está em timeout.")
        if (r := await self.checar_alvo(inter, membro)):
            return await self._recusar(inter, "dessilenciar", membro, r)
        try:
            await membro.timeout(None, reason=f"{inter.user} tirou o timeout")
        except (discord.Forbidden, discord.HTTPException, discord.NotFound) as e:
            await self.bot.banco.auditar("mod:dessilenciar", inter.user.id, membro.id, "falha", type(e).__name__)
            return await responder(inter, explicar_erro_discord(e))
        numero = await self._registrar(inter, "dessilenciar", membro, "timeout removido")
        await responder(inter, f"Timeout de {membro.mention} removido (caso #{numero}).")

    @app_commands.command(name="expulsar", description="Expulsa um membro (ele pode voltar por convite)")
    @app_commands.guild_only()
    @exigir_nivel(NIVEL_GUARDIAO)
    async def expulsar(self, inter: discord.Interaction, membro: discord.Member, motivo: app_commands.Range[str, 3, 400]) -> None:
        if (r := await self.checar_alvo(inter, membro)):
            return await self._recusar(inter, "expulsar", membro, r)
        try:
            await membro.kick(reason=f"{inter.user} · {motivo}"[:480])
        except (discord.Forbidden, discord.HTTPException, discord.NotFound) as e:
            await self.bot.banco.auditar("mod:expulsar", inter.user.id, membro.id, "falha", type(e).__name__)
            return await responder(inter, explicar_erro_discord(e))
        numero = await self._registrar(inter, "expulsar", membro, motivo)
        await responder(inter, f"{membro} expulso (caso #{numero}).")

    @app_commands.command(name="banir", description="Bane um membro (só o dono)")
    @app_commands.describe(membro="Quem será banido", motivo="Motivo", apagar_dias="Mensagens a apagar (0 a 7 dias)")
    @app_commands.guild_only()
    @exigir_nivel(NIVEL_DONO)
    async def banir(self, inter: discord.Interaction, membro: discord.Member, motivo: app_commands.Range[str, 3, 400], apagar_dias: app_commands.Range[int, 0, 7] = 0) -> None:
        if (r := await self.checar_alvo(inter, membro)):
            return await self._recusar(inter, "banir", membro, r)
        try:
            await membro.ban(reason=f"{inter.user} · {motivo}"[:480], delete_message_seconds=apagar_dias * 86400)
        except (discord.Forbidden, discord.HTTPException, discord.NotFound) as e:
            await self.bot.banco.auditar("mod:banir", inter.user.id, membro.id, "falha", type(e).__name__)
            return await responder(inter, explicar_erro_discord(e))
        numero = await self._registrar(inter, "banir", membro, motivo)
        await responder(inter, f"{membro} banido (caso #{numero}).")

    @app_commands.command(name="historico", description="Mostra os casos de um membro")
    @app_commands.guild_only()
    @exigir_nivel(NIVEL_MODERADOR)
    async def historico(self, inter: discord.Interaction, membro: discord.User) -> None:
        casos = await self.bot.banco.casos_de(membro.id, 10)
        if not casos:
            return await responder(inter, f"{membro.mention} não tem casos registrados.")
        linhas = [f"`#{c['numero']}` · {c['tipo']} · <t:{c['criado_em']}:d> · {c['motivo'][:90]}" for c in casos]
        await responder(inter, "\n".join(linhas))

    @app_commands.command(name="limpar", description="Apaga mensagens recentes deste canal (até 100)")
    @app_commands.guild_only()
    @exigir_nivel(NIVEL_MODERADOR)
    async def limpar(self, inter: discord.Interaction, quantidade: app_commands.Range[int, 1, 100]) -> None:
        if not isinstance(inter.channel, discord.TextChannel):
            return await responder(inter, "Só funciona em canal de texto.")
        await inter.response.defer(ephemeral=True)
        try:
            apagadas = await inter.channel.purge(limit=quantidade, reason=f"{inter.user} usou /limpar")
        except (discord.Forbidden, discord.HTTPException) as e:
            await self.bot.banco.auditar("mod:limpar", inter.user.id, inter.channel.id, "falha", type(e).__name__)
            return await responder(inter, explicar_erro_discord(e))
        await self.bot.banco.auditar("mod:limpar", inter.user.id, inter.channel.id, "ok", f"{len(apagadas)} mensagens")
        await responder(inter, f"{len(apagadas)} mensagens apagadas.")

    @app_commands.command(name="automod", description="Liga ou desliga a moderação automática")
    @app_commands.guild_only()
    @exigir_nivel(NIVEL_GUARDIAO)
    async def automod(self, inter: discord.Interaction, ligado: bool) -> None:
        await self.bot.banco.set_config("automod_ligado", "1" if ligado else "0")
        await self.bot.banco.auditar("mod:automod", inter.user.id, "", "ok", "ligado" if ligado else "desligado")
        await responder(inter, "Moderação automática " + ("ligada." if ligado else "desligada."))

    # ------------------------------------------------------------------ automod (conservador)
    @commands.Cog.listener()
    async def on_message(self, msg: discord.Message) -> None:
        if msg.author.bot or msg.guild is None or not isinstance(msg.author, discord.Member):
            return
        try:
            if await self.bot.banco.get_config("automod_ligado", "1") != "1":
                return
            if await util.nivel_do_membro(self.bot, msg.author) >= NIVEL_MODERADOR:
                return
            motivo, segundos = None, 0
            if excesso_de_mencoes({u.id for u in msg.mentions}):
                motivo, segundos = "excesso de menções", MENCOES_TIMEOUT_S
            elif avaliar_flood(self._tempos[msg.author.id], time.monotonic()):
                motivo, segundos = "flood de mensagens", FLOOD_TIMEOUT_S
                self._tempos[msg.author.id].clear()
            if len(self._tempos) > 2000:
                self._tempos.pop(next(iter(self._tempos)))
            if not motivo:
                return
            try:
                await msg.delete()
            except discord.HTTPException:
                pass
            try:
                await msg.author.timeout(timedelta(seconds=segundos), reason=f"automod: {motivo}")
                resultado = "ok"
            except (discord.Forbidden, discord.HTTPException):
                resultado = "falha"
            numero = await self.bot.banco.caso_criar("automod", msg.author.id, self.bot.user.id, motivo, int(time.time()) + segundos)
            await self.bot.banco.auditar("automod", self.bot.user.id, msg.author.id, resultado, motivo)
            await enviar_log(self.bot, f"Caso #{numero} · automod", f"{msg.author.mention} · {motivo} · {util.formatar_duracao(segundos)} · timeout {resultado}", 0xE74C3C)
        except Exception:
            log.exception("automod falhou (a mensagem segue sem punição)")


async def setup(bot) -> None:
    await bot.add_cog(Moderacao(bot))
