"""Sin: /dedicatoria, uma mensagem bonita para alguém do salão. Texto curto, sem menção em massa, com limite de uso."""
from __future__ import annotations

import re

import discord
from discord import app_commands
from discord.ext import commands

from nucleo.cerebro import calcular_humor

_LINKS = re.compile(r"https?://\S+|discord\.gg/\S+", re.I)


class Dedicatoria(commands.Cog):
    def __init__(self, bot) -> None:
        self.bot = bot

    @app_commands.command(name="dedicatoria", description="Escreve uma dedicatória para alguém do salão")
    @app_commands.describe(para="Quem vai receber", mensagem="O que você quer dizer (até 200 caracteres, sem links)")
    @app_commands.checks.cooldown(1, 60.0, key=lambda i: i.user.id)
    @app_commands.guild_only()
    async def dedicatoria(self, inter: discord.Interaction, para: discord.Member, mensagem: app_commands.Range[str, 3, 200]) -> None:
        if para.bot:
            return await inter.response.send_message("Os bots dispensam dedicatórias, mas agradecem a ideia.", ephemeral=True)
        if _LINKS.search(mensagem):
            return await inter.response.send_message("Sem links nas dedicatórias, por favor.", ephemeral=True)
        p = self.bot.personalidade.atual
        hora = self.bot.cerebro._hora() if self.bot.cerebro is not None else 12
        cabeca = p.escolher("dedicatoria", calcular_humor(p.vocabulario, 0, hora, []), nome=para.display_name) or f"Para {para.display_name}."
        texto = discord.utils.escape_mentions(mensagem).replace("@", "")
        embed = discord.Embed(title=cabeca[:250], description=f"*{texto}*", colour=p.cor)
        embed.set_footer(text=f"De {inter.user.display_name}")
        # só a pessoa homenageada é avisada; nunca cargos nem everyone
        await inter.response.send_message(content=para.mention, embed=embed, allowed_mentions=discord.AllowedMentions(users=[para], roles=False, everyone=False))


async def setup(bot) -> None:
    await bot.add_cog(Dedicatoria(bot))
