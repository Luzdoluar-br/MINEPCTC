"""Utilidades comuns dos cogs: níveis da equipe, duração, resposta segura e log no canal da equipe."""
from __future__ import annotations

import logging
import re
from typing import Any

import discord
from discord import app_commands

log = logging.getLogger("anubis.util")

NIVEL_NENHUM, NIVEL_MODERADOR, NIVEL_GUARDIAO, NIVEL_DONO = 0, 1, 2, 3
NOMES_NIVEL = {0: "Membro", 1: "Moderador", 2: "Guardião", 3: "Dono"}
DURACAO_MIN_S, DURACAO_MAX_S = 10, 28 * 86400
SEM_MENCOES = discord.AllowedMentions.none()


async def nivel_do_membro(bot: Any, membro: discord.Member) -> int:
    if membro.id in bot.cfg.dono_ids or membro.id == getattr(membro.guild, "owner_id", None):
        return NIVEL_DONO
    ids_cargos = {r.id for r in membro.roles}
    for chave, nivel in (("dono", NIVEL_DONO), ("guardiao", NIVEL_GUARDIAO), ("moderador", NIVEL_MODERADOR)):
        rid = await bot.banco.get_config_int(f"cargo_{chave}")
        if rid and rid in ids_cargos:
            return nivel
    return NIVEL_NENHUM


def exigir_nivel(minimo: int):
    """Check de slash command. Quem não tem o nível recebe resposta privada e a tentativa vai para a auditoria."""

    async def predicado(inter: discord.Interaction) -> bool:
        membro = inter.user if isinstance(inter.user, discord.Member) else None
        nivel = await nivel_do_membro(inter.client, membro) if membro else NIVEL_NENHUM
        if nivel >= minimo:
            return True
        await inter.client.banco.auditar(f"negado:{inter.command.qualified_name if inter.command else '?'}", inter.user.id, "", "negado", f"nivel {nivel} < {minimo}")
        raise app_commands.CheckFailure("sem_permissao")

    return app_commands.check(predicado)


def parse_duracao(texto: str) -> int | None:
    """'30s', '10m', '2h', '1d', '1h30m', '30 minutos', '2 horas'. Devolve segundos entre 10 s e 28 d, ou None."""
    t = texto.strip().lower().replace(" e ", " ")
    t = re.sub(r"\b(segundos?|seg)\b", "s", t)
    t = re.sub(r"\b(minutos?|min)\b", "m", t)
    t = re.sub(r"\b(horas?|hr?s?)\b", "h", t)
    t = re.sub(r"\b(dias?)\b", "d", t)
    t = re.sub(r"\s+", "", t)
    if not re.fullmatch(r"(\d+[smhd])+", t):
        return None
    total = sum(int(n) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[u] for n, u in re.findall(r"(\d+)([smhd])", t))
    return total if DURACAO_MIN_S <= total <= DURACAO_MAX_S else None


def formatar_duracao(s: int) -> str:
    partes = []
    for nome, v in (("d", 86400), ("h", 3600), ("min", 60), ("s", 1)):
        if s >= v:
            partes.append(f"{s // v}{nome}")
            s %= v
    return " ".join(partes) or "0s"


async def responder(inter: discord.Interaction, texto: str, *, ephemeral: bool = True, **kw: Any) -> None:
    kw.setdefault("allowed_mentions", SEM_MENCOES)
    try:
        if inter.response.is_done():
            await inter.followup.send(texto, ephemeral=ephemeral, **kw)
        else:
            await inter.response.send_message(texto, ephemeral=ephemeral, **kw)
    except discord.HTTPException:
        log.warning("não consegui responder à interação")


async def enviar_log(bot: Any, titulo: str, descricao: str, cor: int = 0x888888) -> bool:
    """Posta no canal de logs da equipe, se existir. Nunca levanta erro."""
    try:
        canal_id = await bot.banco.get_config_int("canal_logs")
        canal = bot.get_channel(canal_id) if canal_id else None
        if canal is None:
            return False
        await canal.send(embed=discord.Embed(title=titulo[:250], description=descricao[:3900], colour=cor), allowed_mentions=SEM_MENCOES)
        return True
    except Exception:
        log.exception("falha ao enviar log")
        return False


def explicar_erro_discord(e: Exception) -> str:
    """Texto claro para o erro mais comum, sem vazar detalhe técnico."""
    if isinstance(e, discord.Forbidden):
        return "Não tenho permissão para isso (meu cargo precisa estar acima do alvo, com a permissão certa)."
    if isinstance(e, discord.NotFound):
        return "Não encontrei isso (a pessoa pode ter saído do servidor)."
    if isinstance(e, discord.HTTPException):
        return "O Discord recusou o pedido. Tente de novo em instantes."
    return "Algo deu errado do meu lado. Já anotei no registro."
