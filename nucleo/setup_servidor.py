"""/criarcanais (temporário, só o dono): monta categorias, canais e cargos do servidor pelo blueprint do projeto e já grava toda a configuração do bot,
sem precisar de /setup. Pode rodar de novo à vontade: reaproveita o que existe e nunca apaga. Depois de usar, `/criarcanais desativar`."""
from __future__ import annotations

import io
import logging

import discord
from discord import app_commands
from discord.ext import commands

from . import estrutura
from .rede import texto_rede
from .util import NIVEL_DONO, exigir_nivel, responder

log = logging.getLogger("anubis.setup")
LIMITE_TEXTO = 1800


class SetupServidor(commands.Cog):
    def __init__(self, bot) -> None:
        self.bot = bot

    criarcanais = app_commands.Group(name="criarcanais", description="Monta o servidor pelo modelo do projeto (uso temporário do dono)", guild_only=True)

    async def _ligado(self) -> bool:
        return await self.bot.banco.get_config("criarcanais_ligado", "1") != "0"

    @criarcanais.command(name="aplicar", description="Cria categorias, canais e cargos que faltam e deixa tudo configurado")
    @app_commands.describe(simular="Sim = só mostra o que seria feito (padrão). Não = cria de verdade")
    @exigir_nivel(NIVEL_DONO)
    async def aplicar(self, inter: discord.Interaction, simular: bool = True) -> None:
        bp = getattr(self.bot, "blueprint", None)
        if bp is None:
            return await responder(inter, "Este bot não tem modelo de servidor (blueprint.json).")
        if not await self._ligado():
            return await responder(inter, "O /criarcanais está desativado. Use `/criarcanais ativar` para liberar de novo.")
        if inter.guild is None or inter.guild.id != self.bot.cfg.guild_id:
            return await responder(inter, "Este servidor não é o configurado para este bot (GUILD_ID).")
        await inter.response.defer(ephemeral=True)
        try:
            rel = await estrutura.aplicar(inter.guild, bp, self.bot.banco, simular=simular, variaveis={"rede": texto_rede()})
        except (discord.Forbidden, discord.HTTPException) as e:
            await self.bot.banco.auditar("criarcanais", inter.user.id, inter.guild.id, "falha", type(e).__name__)
            log.exception("falha ao montar o servidor")
            return await responder(inter, f"O Discord recusou parte do trabalho ({type(e).__name__}). O que já foi criado fica; rode de novo para continuar (nada duplica).")
        except ValueError as e:
            return await responder(inter, f"Modelo inválido: {e}"[:1500])
        if not simular:
            await self.bot.banco.set_config("estrutura_hash", estrutura.hash_blueprint(bp))
        await self.bot.banco.auditar("criarcanais", inter.user.id, inter.guild.id, "ok", "simulação" if simular else f"{len(rel.criados)} criados")
        texto = rel.texto() + ("\n\nPara criar de verdade, rode `/criarcanais aplicar simular:False`." if simular else "\n\nPronto: tudo configurado, sem precisar de /setup. Depois de conferir, use `/criarcanais desativar`.")
        if len(texto) <= LIMITE_TEXTO:
            return await responder(inter, texto)
        await inter.followup.send("Resultado completo no arquivo:", file=discord.File(io.BytesIO(texto.encode()), filename="criarcanais.txt"), ephemeral=True)

    @criarcanais.command(name="desativar", description="Desliga o /criarcanais depois de usar")
    @exigir_nivel(NIVEL_DONO)
    async def desativar(self, inter: discord.Interaction) -> None:
        await self.bot.banco.set_config("criarcanais_ligado", "0")
        await self.bot.banco.auditar("criarcanais:desativar", inter.user.id, "", "ok")
        await responder(inter, "/criarcanais desativado.")

    @criarcanais.command(name="ativar", description="Liga de novo o /criarcanais")
    @exigir_nivel(NIVEL_DONO)
    async def ativar(self, inter: discord.Interaction) -> None:
        await self.bot.banco.set_config("criarcanais_ligado", "1")
        await self.bot.banco.auditar("criarcanais:ativar", inter.user.id, "", "ok")
        await responder(inter, "/criarcanais ativado.")


async def setup(bot) -> None:
    await bot.add_cog(SetupServidor(bot))
