"""Central de Atendimento da Anúbis: o tíquete escolhe a comunidade, cai na categoria dela e só a equipe daquela comunidade vê."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from nucleo import estrutura, suporte
from nucleo.suporte import ModalTiquete, SeletorComunidade, Suporte
from tests.fabrica import GuildFalso, com_banco

RAIZ = Path(__file__).resolve().parent.parent
COMUNIDADES = [
    {"chave": "vulpus", "nome": "VULPUS", "emoji": "🦊", "descricao": "Minecraft"},
    {"chave": "sonhe", "nome": "SONHE", "emoji": "🌙"},
    {"chave": "anubis", "nome": "ANÚBIS", "emoji": "☥"},
]


def _meta() -> dict:
    return json.loads((RAIZ / "bot" / "projeto.json").read_text(encoding="utf-8"))


# a Central de Atendimento é só da Matriz: nos repositórios dos outros projetos (cópia do núcleo) os testes do blueprint não se aplicam
so_da_matriz = pytest.mark.skipif(not _meta().get("tiquetes_comunidades"), reason="projeto sem Central de Atendimento")


def _bot(banco, comunidades=COMUNIDADES):
    return SimpleNamespace(banco=banco, meta={"tiquetes_comunidades": comunidades}, personalidade=SimpleNamespace(atual=SimpleNamespace(cor=0x123456)),
                           cfg=SimpleNamespace(dono_ids=set()), get_channel=lambda i: None)


def _membro(uid=7, nome="ana", cargos=()):
    m = MagicMock(spec=discord.Member)
    m.id, m.name, m.mention, m.roles = uid, nome, f"<@{uid}>", list(cargos)
    m.__str__ = lambda s: nome  # type: ignore[method-assign]
    return m


def _inter(guild, membro, canal=None):
    return SimpleNamespace(guild=guild, user=membro, channel=canal, client=SimpleNamespace(),
                           response=SimpleNamespace(is_done=lambda: False, send_message=AsyncMock(), send_modal=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()), data={})


def _textos(inter) -> str:
    chamadas = inter.response.send_message.await_args_list + inter.followup.send.await_args_list
    return " ".join(str(c.kwargs.get("content") or (c.args[0] if c.args else "")) for c in chamadas)


class GuildDeTiquete(GuildFalso):
    """Guarda as overwrites e a categoria dos tíquetes criados."""

    def __init__(self):
        super().__init__()
        self.criados = []

    async def create_text_channel(self, nome, *, category=None, overwrites=None, topic=None, **kw):
        c = self._novo_canal(nome, "texto", category.id if category else None)
        c.topic, c.mention = topic, f"<#{c.id}>"
        c.overwrites = overwrites or {}
        self.criados.append(c)
        return c


# ------------------------------------------------------------------------------------------------ motor: cargos extras
def test_cargos_extra_entram_como_equipe_so_no_canal_pedido():
    g = GuildFalso()
    dono, vulpus, sonhe = g._role("Anúbis"), g._role("VULPUS"), g._role("SONHE")
    cargos = {"dono": dono, "eq_vulpus": vulpus, "eq_sonhe": sonhe}
    ow = estrutura.sobreposicoes("equipe", "texto", g, cargos, ["eq_vulpus"])
    assert ow[vulpus].view_channel is True and ow[dono].view_channel is True
    assert sonhe not in ow, "equipe do SONHE não pode ver canal da VULPUS"
    assert ow[g.default_role].view_channel is False
    assert sonhe not in estrutura.sobreposicoes("equipe", "texto", g, cargos)


def test_blueprint_com_cargo_extra_inexistente_e_recusado():
    bp = {"cargos": [{"chave": "dono", "nome": "D", "perms": "dono"}],
          "categorias": [{"chave": "c", "nome": "C", "visibilidade": "equipe", "cargos_extra": ["fantasma"],
                          "canais": [{"chave": "x", "nome": "x", "cargos_extra": ["outro"]}]}]}
    problemas = estrutura.validar_blueprint(bp)
    assert any("fantasma" in p for p in problemas) and any("outro" in p for p in problemas)


@so_da_matriz
def test_blueprint_da_anubis_amarra_cada_comunidade_ao_cargo_e_a_categoria():
    bp = estrutura.carregar_blueprint(RAIZ / "bot" / "blueprint.json")
    cargos = {c["chave"] for c in bp["cargos"]}
    categorias = {c["chave"]: c for c in bp["categorias"]}
    for c in _meta()["tiquetes_comunidades"]:
        if c["chave"] == "anubis":  # a Matriz usa a categoria e a equipe da própria Anúbis
            continue
        assert f"eq_{c['chave']}" in cargos, f"falta o cargo da equipe de {c['nome']}"
        cat = categorias[f"tiquetes_{c['chave']}"]
        assert cat["visibilidade"] == "equipe" and f"eq_{c['chave']}" in cat["cargos_extra"]
    assert "tiquetes" in categorias and "cortes" in categorias
    for ch in categorias["cortes"]["canais"]:
        assert ch["cargos_extra"] and ch["cargos_extra"][0].startswith("eq_")
    assert all(not any(p in estrutura.PRESETS[c["perms"]] for p in estrutura.PERMISSOES_PROIBIDAS) for c in bp["cargos"])


@so_da_matriz
def test_aplicar_o_blueprint_guarda_categoria_e_cargo_de_cada_comunidade_sem_duplicar():
    bp = estrutura.carregar_blueprint(RAIZ / "bot" / "blueprint.json")

    async def corpo(b):
        g = GuildFalso()
        await estrutura.aplicar(g, bp, b, simular=False, pausa=0, variaveis={"rede": "lista"})
        for com in ("vulpus", "sonhe"):
            assert await b.get_config_int(f"categoria_tiquetes_{com}") and await b.get_config_int(f"cargo_eq_{com}")
        antes = len(g.channels), len(g.roles)
        rel = await estrutura.aplicar(g, bp, b, simular=False, pausa=0, variaveis={"rede": "lista"})
        assert (len(g.channels), len(g.roles)) == antes and not rel.criados, "segunda aplicação não cria nada"

    com_banco(corpo)


# ------------------------------------------------------------------------------------------------ botão e seletor
def test_botao_com_varias_comunidades_mostra_o_seletor_e_sem_comunidade_abre_o_formulario():
    async def corpo(b):
        inter = _inter(GuildFalso(), _membro())
        inter.client.get_cog = lambda nome: Suporte(_bot(b))
        await suporte.BotaoAbrirTiquete().callback(inter)
        kw = inter.response.send_message.await_args.kwargs
        assert kw["ephemeral"] is True and isinstance(kw["view"], SeletorComunidade)
        menu = kw["view"].children[0]
        assert [o.value for o in menu.options] == ["vulpus", "sonhe", "anubis"] and menu.options[0].label == "VULPUS"
        inter.response.send_modal.assert_not_awaited()

        sem = _inter(GuildFalso(), _membro())
        sem.client.get_cog = lambda nome: Suporte(_bot(b, []))
        await suporte.BotaoAbrirTiquete().callback(sem)
        modal = sem.response.send_modal.await_args.args[0]
        assert isinstance(modal, ModalTiquete) and modal.comunidade is None

        uma = _inter(GuildFalso(), _membro())
        uma.client.get_cog = lambda nome: Suporte(_bot(b, COMUNIDADES[:1]))
        await suporte.BotaoAbrirTiquete().callback(uma)
        assert uma.response.send_modal.await_args.args[0].comunidade == "vulpus"

    asyncio.run(_com(corpo))


async def _com(corpo):
    import os
    import tempfile

    from nucleo.banco import Banco
    with tempfile.TemporaryDirectory() as d:
        b = Banco(os.path.join(d, "t.db"))
        await b.conectar()
        try:
            await corpo(b)
        finally:
            await b.fechar()


def test_escolher_no_menu_abre_o_formulario_com_a_comunidade():
    async def corpo(b):
        view = SeletorComunidade(COMUNIDADES)
        inter = _inter(GuildFalso(), _membro())
        inter.data = {"values": ["sonhe"]}
        await view._escolheu(inter)
        modal = inter.response.send_modal.await_args.args[0]
        assert modal.comunidade == "sonhe" and "SONHE" in modal.title and len(modal.title) <= 45
        inter2 = _inter(GuildFalso(), _membro())
        inter2.data = {"values": ["inexistente"]}
        await view._escolheu(inter2)
        inter2.response.send_modal.assert_not_awaited()
        assert "não existe" in _textos(inter2)

    asyncio.run(_com(corpo))


# ------------------------------------------------------------------------------------------------ criação do tíquete
def test_tiquete_cai_na_categoria_da_comunidade_e_so_a_equipe_dela_ve():
    async def corpo(b):
        g = GuildDeTiquete()
        cat_sonhe, cat_geral = g._novo_canal("🎫 TÍQUETES · SONHE", "categoria"), g._novo_canal("🎫 TÍQUETES", "categoria")
        r_sonhe, r_vulpus, r_dono = g._role("SONHE eq"), g._role("VULPUS eq"), g._role("Anúbis")
        g.roles += [r_sonhe, r_vulpus, r_dono]
        for chave, valor in (("categoria_tiquetes_sonhe", cat_sonhe.id), ("categoria_tiquetes", cat_geral.id), ("cargo_eq_sonhe", r_sonhe.id),
                             ("cargo_eq_vulpus", r_vulpus.id), ("cargo_dono", r_dono.id)):
            await b.set_config(chave, valor)
        cog = Suporte(_bot(b))
        membro = _membro()
        inter = _inter(g, membro)
        await cog.criar_tiquete(inter, "Perdi acesso", "não consigo entrar", "sonhe")
        canal = g.criados[0]
        assert canal.category_id == cat_sonhe.id and canal.topic.endswith("· sonhe")
        assert r_sonhe in canal.overwrites and r_dono in canal.overwrites and r_vulpus not in canal.overwrites
        assert canal.overwrites[g.default_role].view_channel is False and canal.overwrites[membro].view_channel is True
        enviado = canal.send.await_args
        assert enviado.kwargs["embed"].footer.text == "Comunidade: SONHE" and "Tíquete criado" in _textos(inter)
        linha = await b.um("SELECT * FROM tiquetes WHERE canal_id = ?", (str(canal.id),))
        assert linha is not None and linha["estado"] == "aberto"

    asyncio.run(_com(corpo))


def test_comunidade_sem_categoria_propria_usa_a_categoria_geral_e_comunidade_falsa_e_recusada():
    async def corpo(b):
        g = GuildDeTiquete()
        geral = g._novo_canal("🎫 TÍQUETES", "categoria")
        await b.set_config("categoria_tiquetes", geral.id)
        cog = Suporte(_bot(b))
        inter = _inter(g, _membro())
        await cog.criar_tiquete(inter, "Dúvida sobre a rede", "", "anubis")
        assert g.criados[0].category_id == geral.id
        falso = _inter(g, _membro(uid=8, nome="bia"))
        await cog.criar_tiquete(falso, "Teste", "", "pctc")
        assert len(g.criados) == 1 and "não recebe tíquetes" in _textos(falso)

    asyncio.run(_com(corpo))


def test_projeto_sem_comunidades_continua_com_o_atendimento_simples():
    async def corpo(b):
        g = GuildDeTiquete()
        geral = g._novo_canal("🎫 TÍQUETES", "categoria")
        await b.set_config("categoria_tiquetes", geral.id)
        cog = Suporte(_bot(b, []))
        inter = _inter(g, _membro())
        await cog.criar_tiquete(inter, "Preciso de ajuda", "")
        canal = g.criados[0]
        assert canal.category_id == geral.id and " · " not in canal.topic
        assert canal.send.await_args.kwargs["embed"].footer.text is None

    asyncio.run(_com(corpo))


def test_equipe_da_comunidade_fecha_so_os_tiquetes_da_propria_comunidade():
    async def corpo(b):
        g = GuildFalso()
        r_sonhe, r_vulpus = g._role("SONHE eq"), g._role("VULPUS eq")
        await b.set_config("cargo_eq_sonhe", r_sonhe.id)
        await b.set_config("cargo_eq_vulpus", r_vulpus.id)
        cog = Suporte(_bot(b))
        canal_sonhe = SimpleNamespace(topic="Tíquete de 7 · sonhe")
        assert await cog._equipe_da_comunidade(_membro(cargos=[r_sonhe]), canal_sonhe) is True
        assert await cog._equipe_da_comunidade(_membro(cargos=[r_vulpus]), canal_sonhe) is False
        assert await cog._equipe_da_comunidade(_membro(), canal_sonhe) is False
        assert await cog._equipe_da_comunidade(_membro(cargos=[r_sonhe]), SimpleNamespace(topic="Tíquete de 7")) is False
        assert await cog._equipe_da_comunidade(_membro(cargos=[r_sonhe]), SimpleNamespace(topic=None)) is False

    asyncio.run(_com(corpo))
