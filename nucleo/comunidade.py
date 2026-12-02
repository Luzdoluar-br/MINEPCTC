"""Anúncios oficiais da equipe no canal de anúncios. Nunca marca ninguém além do cargo opcional escolhido pela equipe."""
from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from .util import NIVEL_GUARDIAO, SEM_MENCOES, exigir_nivel, explicar_erro_discord, responder

log = logging.getLogger("anubis.comunidade")


class Comunidade(commands.Cog):
    def __init__(self, bot) -> None:
        self.bot = bot

    @app_commands.command(name="anunciar", description="Publica um anúncio oficial no canal de anúncios")
    @app_commands.describe(titulo="Título curto", texto="Mensagem do anúncio")
    @app_commands.guild_only()
    @exigir_nivel(NIVEL_GUARDIAO)
    async def anunciar(self, inter: discord.Interaction, titulo: app_commands.Range[str, 3, 120], texto: app_commands.Range[str, 5, 1800]) -> None:
        canal_id = await self.bot.banco.get_config_int("canal_anuncios")
        canal = inter.guild.get_channel(canal_id) if inter.guild and canal_id else None
        if not isinstance(canal, discord.TextChannel):
            return await responder(inter, "O canal de anúncios ainda não foi configurado.")
        embed = discord.Embed(title=titulo, description=texto.replace("@everyone", "everyone").replace("@here", "here"), colour=self.bot.personalidade.atual.cor)
        embed.set_footer(text=f"por {inter.user.display_name}")
        try:
            await canal.send(embed=embed, allowed_mentions=SEM_MENCOES)
        except discord.HTTPException as e:
            await self.bot.banco.auditar("anunciar", inter.user.id, canal.id, "falha", type(e).__name__)
            return await responder(inter, explicar_erro_discord(e))
        await self.bot.banco.auditar("anunciar", inter.user.id, canal.id, "ok", titulo[:100])
        await responder(inter, f"Anúncio publicado em {canal.mention}.")


async def setup(bot) -> None:
    await bot.add_cog(Comunidade(bot))
