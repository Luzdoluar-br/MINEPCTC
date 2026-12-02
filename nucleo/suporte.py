"""Suporte da comunidade: tíquetes (canal privado), sugestões e denúncias. Botões persistentes (sobrevivem a reinício)."""
from __future__ import annotations

import logging
import time
from collections import defaultdict, deque

import discord
from discord import app_commands
from discord.ext import commands

from . import util
from .banco import agora
from .util import NIVEL_MODERADOR, SEM_MENCOES, enviar_log, exigir_nivel, responder

log = logging.getLogger("anubis.suporte")

DENUNCIAS_POR_HORA = 3
SUGESTOES_POR_HORA = 5
TIQUETES_ABERTOS_MAX = 1


def estourou_limite(tempos: deque, agora_s: float, maximo: int, janela_s: float = 3600) -> bool:
    """True se a pessoa já usou `maximo` vezes na janela. Registra o uso quando ainda cabe."""
    while tempos and agora_s - tempos[0] > janela_s:
        tempos.popleft()
    if len(tempos) >= maximo:
        return True
    tempos.append(agora_s)
    return False


def _cog(inter: discord.Interaction) -> "Suporte":
    return inter.client.get_cog("Suporte")  # type: ignore[return-value]


# ---------------------------------------------------------------------------------------------------- botões persistentes
class BotaoAbrirTiquete(discord.ui.DynamicItem[discord.ui.Button], template=r"anubis:tiquete:abrir"):
    def __init__(self) -> None:
        super().__init__(discord.ui.Button(label="Abrir tíquete", style=discord.ButtonStyle.primary, custom_id="anubis:tiquete:abrir", emoji="🎫"))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):  # noqa: ANN001
        return cls()

    async def callback(self, interaction: discord.Interaction) -> None:
        """Sem comunidades configuradas (projeto comum): abre direto o formulário. Com várias (Central da Anúbis): primeiro escolhe o servidor."""
        comunidades = _cog(interaction).comunidades()
        if not comunidades:
            return await interaction.response.send_modal(ModalTiquete())
        if len(comunidades) == 1:
            return await interaction.response.send_modal(ModalTiquete(comunidades[0]["chave"], comunidades[0]["nome"]))
        await interaction.response.send_message("Para qual comunidade é o atendimento?", view=SeletorComunidade(comunidades), ephemeral=True)


class SeletorComunidade(discord.ui.View):
    """Menu efêmero (some sozinho): a pessoa escolhe a comunidade e o formulário abre já com ela."""

    def __init__(self, comunidades: list[dict]) -> None:
        super().__init__(timeout=120)
        self._por_chave = {c["chave"]: c for c in comunidades}
        opcoes = [discord.SelectOption(label=c["nome"], value=c["chave"], emoji=c.get("emoji") or None, description=(c.get("descricao") or "")[:100] or None) for c in comunidades[:25]]
        menu = discord.ui.Select(placeholder="Escolha a comunidade…", options=opcoes, min_values=1, max_values=1)
        menu.callback = self._escolheu  # type: ignore[method-assign]
        self.add_item(menu)

    async def _escolheu(self, interaction: discord.Interaction) -> None:
        chave = interaction.data["values"][0]  # type: ignore[index]
        c = self._por_chave.get(chave)
        if c is None:
            return await responder(interaction, "Essa opção não existe mais. Abra o painel de novo.")
        await interaction.response.send_modal(ModalTiquete(c["chave"], c["nome"]))


class BotaoFecharTiquete(discord.ui.DynamicItem[discord.ui.Button], template=r"anubis:tiquete:fechar:(?P<id>[0-9]+)"):
    def __init__(self, tid: int) -> None:
        super().__init__(discord.ui.Button(label="Fechar tíquete", style=discord.ButtonStyle.danger, custom_id=f"anubis:tiquete:fechar:{tid}", emoji="🔒"))
        self.tid = tid

    @classmethod
    async def from_custom_id(cls, interaction, item, match):  # noqa: ANN001
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await _cog(interaction).fechar_tiquete(interaction, self.tid)


class BotaoDenuncia(discord.ui.DynamicItem[discord.ui.Button], template=r"anubis:den:(?P<acao>assumir|arquivar):(?P<id>[0-9]+)"):
    def __init__(self, acao: str, did: int) -> None:
        rotulo, estilo = ("Assumir", discord.ButtonStyle.primary) if acao == "assumir" else ("Arquivar", discord.ButtonStyle.secondary)
        super().__init__(discord.ui.Button(label=rotulo, style=estilo, custom_id=f"anubis:den:{acao}:{did}"))
        self.acao, self.did = acao, did

    @classmethod
    async def from_custom_id(cls, interaction, item, match):  # noqa: ANN001
        return cls(match["acao"], int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await _cog(interaction).atualizar_denuncia(interaction, self.did, self.acao)


class ModalTiquete(discord.ui.Modal, title="Abrir tíquete"):
    assunto = discord.ui.TextInput(label="Sobre o que é?", placeholder="Resuma em uma frase", min_length=3, max_length=100)
    detalhes = discord.ui.TextInput(label="Conte mais", style=discord.TextStyle.paragraph, required=False, max_length=800)

    def __init__(self, comunidade: str | None = None, nome_comunidade: str | None = None) -> None:
        super().__init__()
        self.comunidade = comunidade
        if nome_comunidade:
            self.title = f"Tíquete · {nome_comunidade}"[:45]

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await _cog(interaction).criar_tiquete(interaction, str(self.assunto), str(self.detalhes), self.comunidade)


# ---------------------------------------------------------------------------------------------------- cog
class Suporte(commands.Cog):
    def __init__(self, bot) -> None:
        self.bot = bot
        self._den: dict[int, deque] = defaultdict(deque)
        self._sug: dict[int, deque] = defaultdict(deque)

    async def cog_load(self) -> None:
        self.bot.add_dynamic_items(BotaoAbrirTiquete, BotaoFecharTiquete, BotaoDenuncia)

    def comunidades(self) -> list[dict]:
        """Comunidades que recebem tíquetes neste bot (`tiquetes_comunidades` no projeto.json). Vazio = atendimento comum, sem seletor."""
        brutas = getattr(self.bot, "meta", {}).get("tiquetes_comunidades", [])
        return [c for c in brutas if isinstance(c, dict) and c.get("chave") and c.get("nome")]

    async def _cargos_da_equipe(self, guild: discord.Guild, comunidade: str | None = None) -> list[discord.Role]:
        saida = []
        chaves = ["dono", "guardiao", "moderador"] + ([f"eq_{comunidade}"] if comunidade else [])  # eq_<comunidade>: equipe daquela comunidade
        for chave in chaves:
            rid = await self.bot.banco.get_config_int(f"cargo_{chave}")
            if rid and (r := guild.get_role(rid)):
                saida.append(r)
        return saida

    # ------------------------------------------------------------------ tíquetes
    tiquete = app_commands.Group(name="tiquete", description="Atendimento privado com a equipe", guild_only=True)

    @tiquete.command(name="painel", description="Publica neste canal o botão para abrir tíquetes")
    @exigir_nivel(NIVEL_MODERADOR)
    async def painel(self, inter: discord.Interaction) -> None:
        pers = self.bot.personalidade.atual
        if self.comunidades():
            texto = "Precisa falar com a equipe de uma comunidade da rede? Toque no botão, escolha o servidor e conte o que houve. Só você e a equipe daquela comunidade veem o canal que será criado."
        else:
            texto = "Precisa falar com a equipe em particular? Toque no botão. Só você e a equipe veem o canal que será criado."
        embed = discord.Embed(title="🎫 Atendimento", description=texto, colour=pers.cor)
        view = discord.ui.View(timeout=None)
        view.add_item(BotaoAbrirTiquete())
        await inter.channel.send(embed=embed, view=view, allowed_mentions=SEM_MENCOES)  # type: ignore[union-attr]
        await self.bot.banco.auditar("tiquete:painel", inter.user.id, getattr(inter.channel, "id", ""), "ok")
        await responder(inter, "Painel publicado.")

    async def criar_tiquete(self, inter: discord.Interaction, assunto: str, detalhes: str, comunidade: str | None = None) -> None:
        guild, membro = inter.guild, inter.user
        if guild is None or not isinstance(membro, discord.Member):
            return await responder(inter, "Isso só funciona dentro do servidor.")
        abertos = await self.bot.banco.todos("SELECT canal_id FROM tiquetes WHERE usuario_id = ? AND estado = 'aberto'", (str(membro.id),))
        vivos = [r for r in abertos if guild.get_channel(int(r["canal_id"]))]
        if len(vivos) >= TIQUETES_ABERTOS_MAX:
            return await responder(inter, f"Você já tem um tíquete aberto: <#{vivos[0]['canal_id']}>.")
        if comunidade and comunidade not in {c["chave"] for c in self.comunidades()}:
            return await responder(inter, "Essa comunidade não recebe tíquetes por aqui. Abra o painel de novo.")
        categoria_id = (await self.bot.banco.get_config_int(f"categoria_tiquetes_{comunidade}") if comunidade else None) or await self.bot.banco.get_config_int("categoria_tiquetes")
        categoria = guild.get_channel(categoria_id) if categoria_id else None
        equipe = await self._cargos_da_equipe(guild, comunidade)
        ow: dict = {guild.default_role: discord.PermissionOverwrite(view_channel=False), membro: discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True, read_message_history=True)}
        for r in equipe:
            ow[r] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, manage_messages=True)
        if guild.me is not None:
            ow[guild.me] = discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True, read_message_history=True, manage_channels=True)
        try:
            canal = await guild.create_text_channel(f"tiquete-{membro.name}"[:90], category=categoria if isinstance(categoria, discord.CategoryChannel) else None, overwrites=ow,
                                                    topic=f"Tíquete de {membro.id}" + (f" · {comunidade}" if comunidade else ""), reason=f"Tíquete aberto por {membro}")
        except (discord.Forbidden, discord.HTTPException) as e:
            await self.bot.banco.auditar("tiquete:abrir", membro.id, "", "falha", type(e).__name__)
            return await responder(inter, util.explicar_erro_discord(e))
        tid = await self.bot.banco.executar("INSERT INTO tiquetes (canal_id, usuario_id, assunto, criado_em) VALUES (?, ?, ?, ?)", (str(canal.id), str(membro.id), assunto[:100], agora()))
        view = discord.ui.View(timeout=None)
        view.add_item(BotaoFecharTiquete(tid))
        nome_com = next((c["nome"] for c in self.comunidades() if c["chave"] == comunidade), None)
        embed = discord.Embed(title=f"Tíquete #{tid} · {assunto[:200]}", description=(detalhes or "Sem detalhes.")[:1500], colour=self.bot.personalidade.atual.cor)
        if nome_com:
            embed.set_footer(text=f"Comunidade: {nome_com}")
        await canal.send(f"{membro.mention}, a equipe já vai te responder.", embed=embed, view=view, allowed_mentions=discord.AllowedMentions(users=[membro]))
        await self.bot.banco.auditar("tiquete:abrir", membro.id, canal.id, "ok", f"#{tid}" + (f" · {comunidade}" if comunidade else ""))
        await enviar_log(self.bot, f"Tíquete #{tid} aberto" + (f" · {nome_com}" if nome_com else ""), f"{membro.mention} · {assunto[:100]} · {canal.mention}", 0x3498DB)
        await responder(inter, f"Tíquete criado: {canal.mention}")

    async def _equipe_da_comunidade(self, membro: discord.abc.User, canal: object) -> bool:
        """A equipe de uma comunidade (cargo eq_<comunidade>) fecha os tíquetes DAQUELA comunidade (a comunidade vem do tópico do canal)."""
        topico = getattr(canal, "topic", None) or ""
        if " · " not in topico or not isinstance(membro, discord.Member):
            return False
        chave = topico.split(" · ", 1)[1].strip()
        rid = await self.bot.banco.get_config_int(f"cargo_eq_{chave}")
        return bool(rid) and any(r.id == rid for r in membro.roles)

    async def fechar_tiquete(self, inter: discord.Interaction, tid: int) -> None:
        linha = await self.bot.banco.um("SELECT * FROM tiquetes WHERE id = ?", (tid,))
        if linha is None or linha["estado"] != "aberto":
            return await responder(inter, "Esse tíquete já foi fechado.")
        membro = inter.user
        nivel = await util.nivel_do_membro(self.bot, membro) if isinstance(membro, discord.Member) else 0
        if nivel < NIVEL_MODERADOR and str(membro.id) != linha["usuario_id"] and not await self._equipe_da_comunidade(membro, inter.channel):
            await self.bot.banco.auditar("tiquete:fechar", membro.id, tid, "negado", "sem permissão")
            return await responder(inter, "Só quem abriu ou a equipe fecha o tíquete.")
        canal = inter.channel
        await self.bot.banco.executar("UPDATE tiquetes SET estado = 'fechado', fechado_em = ? WHERE id = ?", (agora(), tid))
        await self.bot.banco.auditar("tiquete:fechar", membro.id, tid, "ok")
        await responder(inter, "Tíquete fechado. O canal fica guardado para a equipe (nada é apagado).", ephemeral=False)
        if isinstance(canal, discord.TextChannel):
            try:  # tira a pessoa do canal e renomeia; a equipe apaga quando quiser
                dono = inter.guild.get_member(int(linha["usuario_id"])) if inter.guild else None
                if dono is not None:
                    await canal.set_permissions(dono, overwrite=None, reason="tíquete fechado")
                await canal.edit(name=f"fechado-{tid}", reason="tíquete fechado")
            except discord.HTTPException:
                log.warning("não consegui trancar o canal do tíquete %s", tid)

    # ------------------------------------------------------------------ sugestões
    @app_commands.command(name="sugerir", description="Envia uma sugestão para a comunidade votar")
    @app_commands.describe(texto="Sua ideia")
    @app_commands.guild_only()
    async def sugerir(self, inter: discord.Interaction, texto: app_commands.Range[str, 10, 900]) -> None:
        if estourou_limite(self._sug[inter.user.id], time.monotonic(), SUGESTOES_POR_HORA):
            return await responder(inter, f"Calma: no máximo {SUGESTOES_POR_HORA} sugestões por hora.")
        canal_id = await self.bot.banco.get_config_int("canal_sugestoes")
        canal = inter.guild.get_channel(canal_id) if inter.guild and canal_id else None
        if not isinstance(canal, discord.TextChannel):
            return await responder(inter, "O canal de sugestões ainda não foi configurado.")
        sid = await self.bot.banco.executar("INSERT INTO sugestoes (usuario_id, texto, criado_em) VALUES (?, ?, ?)", (str(inter.user.id), texto, agora()))
        embed = discord.Embed(title=f"💡 Sugestão #{sid}", description=texto, colour=self.bot.personalidade.atual.cor)
        embed.set_footer(text=f"de {inter.user.display_name} · aberta")
        try:
            msg = await canal.send(embed=embed, allowed_mentions=SEM_MENCOES)
            for emoji in ("👍", "👎"):
                await msg.add_reaction(emoji)
        except discord.HTTPException as e:
            await self.bot.banco.auditar("sugerir", inter.user.id, sid, "falha", type(e).__name__)
            return await responder(inter, util.explicar_erro_discord(e))
        await self.bot.banco.executar("UPDATE sugestoes SET mensagem_id = ? WHERE id = ?", (str(msg.id), sid))
        await self.bot.banco.auditar("sugerir", inter.user.id, sid, "ok")
        await responder(inter, f"Sugestão #{sid} publicada em {canal.mention}.")

    @app_commands.command(name="sugestao-decidir", description="Marca uma sugestão como aprovada, recusada ou feita")
    @app_commands.choices(estado=[app_commands.Choice(name="aprovada", value="aprovada"), app_commands.Choice(name="recusada", value="recusada"), app_commands.Choice(name="feita", value="feita")])
    @app_commands.guild_only()
    @exigir_nivel(NIVEL_MODERADOR)
    async def sugestao_decidir(self, inter: discord.Interaction, numero: int, estado: app_commands.Choice[str], resposta: str = "") -> None:
        linha = await self.bot.banco.um("SELECT * FROM sugestoes WHERE id = ?", (numero,))
        if linha is None:
            return await responder(inter, "Não achei essa sugestão.")
        await self.bot.banco.executar("UPDATE sugestoes SET estado = ? WHERE id = ?", (estado.value, numero))
        await self.bot.banco.auditar("sugestao:decidir", inter.user.id, numero, "ok", estado.value)
        canal_id = await self.bot.banco.get_config_int("canal_sugestoes")
        canal = inter.guild.get_channel(canal_id) if inter.guild else None
        try:
            if isinstance(canal, discord.TextChannel) and linha["mensagem_id"]:
                msg = await canal.fetch_message(int(linha["mensagem_id"]))
                emb = msg.embeds[0] if msg.embeds else discord.Embed(description=linha["texto"])
                emb.colour = {"aprovada": 0x2ECC71, "recusada": 0xE74C3C, "feita": 0x9B59B6}[estado.value]
                emb.set_footer(text=f"{estado.value} por {inter.user.display_name}" + (f" · {resposta[:150]}" if resposta else ""))
                await msg.edit(embed=emb)
        except discord.HTTPException:
            log.warning("não consegui editar a mensagem da sugestão %s", numero)
        await responder(inter, f"Sugestão #{numero} marcada como {estado.value}.")

    # ------------------------------------------------------------------ denúncias
    @app_commands.command(name="denunciar", description="Denuncia um membro de forma privada para a equipe")
    @app_commands.describe(membro="Quem você está denunciando", motivo="O que aconteceu (links ou prints ajudam)")
    @app_commands.guild_only()
    async def denunciar(self, inter: discord.Interaction, membro: discord.Member, motivo: app_commands.Range[str, 10, 900]) -> None:
        if membro.id == inter.user.id:
            return await responder(inter, "Você não pode denunciar a si mesmo.")
        if estourou_limite(self._den[inter.user.id], time.monotonic(), DENUNCIAS_POR_HORA):
            return await responder(inter, f"Você já fez {DENUNCIAS_POR_HORA} denúncias na última hora. Se for urgente, abra um tíquete.")
        canal_id = await self.bot.banco.get_config_int("canal_denuncias")
        canal = inter.guild.get_channel(canal_id) if inter.guild and canal_id else None
        if not isinstance(canal, discord.TextChannel):
            return await responder(inter, "O canal de denúncias ainda não foi configurado. Fale com a equipe.")
        did = await self.bot.banco.executar("INSERT INTO denuncias (autor_id, alvo_id, motivo, criado_em) VALUES (?, ?, ?, ?)", (str(inter.user.id), str(membro.id), motivo, agora()))
        embed = discord.Embed(title=f"🚩 Denúncia #{did}", description=motivo, colour=0xE74C3C)
        embed.add_field(name="Denunciado", value=f"{membro.mention} (`{membro.id}`)")
        embed.add_field(name="Denunciante", value=f"{inter.user.mention}")
        view = discord.ui.View(timeout=None)
        view.add_item(BotaoDenuncia("assumir", did))
        view.add_item(BotaoDenuncia("arquivar", did))
        try:
            msg = await canal.send(embed=embed, view=view, allowed_mentions=SEM_MENCOES)
        except discord.HTTPException as e:
            await self.bot.banco.auditar("denunciar", inter.user.id, membro.id, "falha", type(e).__name__)
            return await responder(inter, util.explicar_erro_discord(e))
        await self.bot.banco.executar("UPDATE denuncias SET mensagem_id = ? WHERE id = ?", (str(msg.id), did))
        await self.bot.banco.auditar("denunciar", inter.user.id, membro.id, "ok", f"#{did}")
        await responder(inter, f"Denúncia #{did} enviada em sigilo para a equipe. Obrigada por avisar.")

    async def atualizar_denuncia(self, inter: discord.Interaction, did: int, acao: str) -> None:
        nivel = await util.nivel_do_membro(self.bot, inter.user) if isinstance(inter.user, discord.Member) else 0
        if nivel < NIVEL_MODERADOR:
            await self.bot.banco.auditar(f"denuncia:{acao}", inter.user.id, did, "negado", "sem permissão")
            return await responder(inter, "Só a equipe mexe nas denúncias.")
        estado = "assumida" if acao == "assumir" else "arquivada"
        await self.bot.banco.executar("UPDATE denuncias SET estado = ?, responsavel_id = ? WHERE id = ?", (estado, str(inter.user.id), did))
        await self.bot.banco.auditar(f"denuncia:{acao}", inter.user.id, did, "ok")
        try:
            msg = inter.message
            if msg and msg.embeds:
                emb = msg.embeds[0]
                emb.colour = 0xF1C40F if acao == "assumir" else 0x95A5A6
                emb.set_footer(text=f"{estado} por {inter.user.display_name}")
                nova = None
                if acao == "assumir":  # depois de assumida só resta arquivar
                    nova = discord.ui.View(timeout=None)
                    nova.add_item(BotaoDenuncia("arquivar", did))
                await inter.response.edit_message(embed=emb, view=nova)
                return
        except discord.HTTPException:
            pass
        await responder(inter, f"Denúncia #{did} {estado}.")


async def setup(bot) -> None:
    await bot.add_cog(Suporte(bot))
