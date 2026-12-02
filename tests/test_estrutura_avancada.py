"""Servidor que já tem vida (caso do SONHE): fórum, cargo ligado por id, posicionamento de itens novos e hierarquia de cargos intocada."""
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from nucleo import estrutura
from nucleo.banco import Banco
from tests.fabrica import GuildFalso, com_banco


def _servidor():
    g = GuildFalso()
    g.cat_a = g._novo_canal("𝗗 𝗘 𝗦 𝗣 𝗘 𝗥 𝗧 𝗔 𝗥", "categoria")
    g.cat_b = g._novo_canal("𝗣 𝗔 𝗦 𝗦 𝗔 𝗚 𝗘 𝗠", "categoria")
    g.novidades = g._novo_canal("📼˳⌡novidades", "texto", g.cat_a.id)
    g.sala = g._novo_canal("💬˳⌡sala-de-estar", "texto", g.cat_b.id)
    g.divisor = g._role("───────── ANÚBIS ─────────")
    g.dono = g._role("👑 ANÚBIS")
    g.roles += [g.divisor, g.dono]
    g.divisor.position, g.dono.position = 24, 23
    return g


BP = {
    "cargos": [
        {"chave": "dono", "nome": "👑 ANÚBIS", "perms": "dono", "id": None},
        {"chave": "silenciado", "nome": "🔇 Silenciado", "perms": "silenciado"},
    ],
    "categorias": [
        {"chave": "despertar", "nome": "DESPERTAR", "canais": [
            {"chave": "servidores", "funcao": "servidores", "nome": "servidores", "visibilidade": "leitura", "depois_de": "novidades", "mensagem": {"titulo": "Rede", "texto": "{rede}"}},
        ]},
        {"chave": "comunidade", "nome": "COMUNIDADE", "depois_de": "PASSAGEM", "canais": [
            {"chave": "apresentacoes", "nome": "apresentações"},
            {"chave": "diario", "nome": "diário-de-sonhos", "tipo": "forum", "topico": "Um post por sonho.", "mensagem": {"texto": "ignorada em fórum"}},
        ]},
    ],
}


def _bp(g):
    bp = copy.deepcopy(BP)
    bp["cargos"][0]["id"] = g.dono.id
    return bp


def test_cargo_ligado_por_id_nao_confunde_com_o_separador_de_mesmo_nome():
    g = _servidor()
    sem_id = estrutura.planejar(estrutura.instantaneo_de(g), {"cargos": [{"chave": "dono", "nome": "👑 ANÚBIS", "perms": "dono"}], "categorias": []})
    assert sem_id[0].alvo_id == g.divisor.id, "sem id, o nome ambíguo casa com o primeiro (por isso o blueprint do SONHE usa id)"
    com_id = estrutura.planejar(estrutura.instantaneo_de(g), {"cargos": [{"chave": "dono", "nome": "👑 ANÚBIS", "perms": "dono", "id": g.dono.id}], "categorias": []})
    assert com_id[0].alvo_id == g.dono.id and com_id[0].estado == "reaproveitar"
    inexistente = estrutura.planejar(estrutura.instantaneo_de(g), {"cargos": [{"chave": "dono", "nome": "Outro", "perms": "dono", "id": 424242}], "categorias": []})
    assert inexistente[0].estado == "criar"


def test_validacao_aceita_forum_e_recusa_id_e_depois_de_invalidos():
    g = _servidor()
    assert estrutura.validar_blueprint(_bp(g)) == []
    ruim = _bp(g)
    ruim["cargos"][0]["id"] = "abc"
    ruim["categorias"][0]["canais"][0]["depois_de"] = 7
    ruim["categorias"][1]["depois_de"] = ["x"]
    texto = " ".join(estrutura.validar_blueprint(ruim))
    assert "id precisa ser" in texto and "depois_de precisa ser um nome de canal" in texto and "depois_de precisa ser um nome de categoria" in texto


def test_aplicar_em_servidor_vivo_cria_so_o_novo_e_posiciona_depois_do_indicado():
    async def corpo(b: Banco):
        g = _servidor()
        antes = list(g.channels)
        await estrutura.aplicar(g, _bp(g), b, simular=False, pausa=0, variaveis={"rede": "LISTA"})
        novos = [c for c in g.channels if c not in antes]
        assert {c.name for c in novos} == {"servidores", "COMUNIDADE", "apresentações", "diário-de-sonhos"}
        cat = next(c for c in novos if c.name == "COMUNIDADE")
        servidores = next(c for c in novos if c.name == "servidores")
        cat.move.assert_awaited_once()
        assert cat.move.await_args.kwargs["after"] is g.cat_b, "categoria nova vai logo depois de PASSAGEM"
        servidores.move.assert_awaited_once()
        assert servidores.move.await_args.kwargs["after"] is g.novidades, "canal novo vai logo depois de novidades"
        for velho in antes:
            velho.move.assert_not_awaited()  # nada do que já existia é movido
            velho.edit.assert_not_awaited()
        forum = next(c for c in novos if c.name == "diário-de-sonhos")
        assert isinstance(forum, discord.ForumChannel) and not forum.send.await_count
        assert await b.get_config_int("canal_servidores") == servidores.id and await b.get_config_int("cargo_dono") == g.dono.id

    com_banco(corpo)


def test_segunda_rodada_nao_cria_nem_move_de_novo():
    async def corpo(b: Banco):
        g = _servidor()
        bp = _bp(g)
        await estrutura.aplicar(g, bp, b, simular=False, pausa=0)
        n = len(g.channels)
        movimentos = sum(c.move.await_count for c in g.channels)
        rel = await estrutura.aplicar(g, bp, b, simular=False, pausa=0)
        assert len(g.channels) == n and not rel.criados and sum(c.move.await_count for c in g.channels) == movimentos

    com_banco(corpo)


def test_hierarquia_de_cargos_que_ja_existia_nunca_e_reordenada():
    async def corpo(b: Banco):
        g = _servidor()
        antes = (g.dono.position, g.divisor.position)
        await estrutura.aplicar(g, _bp(g), b, simular=False, pausa=0)  # "dono" já existe; "silenciado" é criado
        g.edit_role_positions.assert_awaited_once()
        movidos = {r.name for r in g.edit_role_positions.await_args.args[0]}
        assert movidos == {"🔇 Silenciado"}, "só o cargo criado nesta execução entra na ordenação"
        assert (g.dono.position, g.divisor.position) == antes
        g.edit_role_positions.reset_mock()
        await estrutura.aplicar(g, _bp(g), b, simular=False, pausa=0)
        g.edit_role_positions.assert_not_awaited()

    com_banco(corpo)


def test_forum_vira_texto_sem_comunidade_e_a_rodada_seguinte_nao_duplica():
    async def corpo(b: Banco):
        g = _servidor()
        g.create_forum = AsyncMock(side_effect=discord.HTTPException(SimpleNamespace(status=400, reason="x"), "Community only"))
        bp = _bp(g)
        rel = await estrutura.aplicar(g, bp, b, simular=False, pausa=0)
        diario = [c for c in g.channels if c.name == "diário-de-sonhos"]
        assert len(diario) == 1 and isinstance(diario[0], discord.TextChannel) and any("fórum" in a and "virou canal de texto" in a for a in rel.avisos)
        rel2 = await estrutura.aplicar(g, bp, b, simular=False, pausa=0)
        assert len([c for c in g.channels if c.name == "diário-de-sonhos"]) == 1 and not rel2.criados

    com_banco(corpo)


def test_referencia_inexistente_vira_aviso_e_nao_quebra():
    async def corpo(b: Banco):
        g = _servidor()
        bp = _bp(g)
        bp["categorias"][1]["depois_de"] = "NAO EXISTE"
        rel = await estrutura.aplicar(g, bp, b, simular=False, pausa=0)
        assert any("não achei «NAO EXISTE»" in a for a in rel.avisos) and any(c.name == "COMUNIDADE" for c in g.channels)

    com_banco(corpo)


def test_falha_ao_mover_vira_aviso():
    async def corpo(b: Banco):
        g = _servidor()
        original = g._novo_canal

        def com_move_quebrado(nome, tipo, pai=None):
            c = original(nome, tipo, pai)
            c.move = AsyncMock(side_effect=discord.Forbidden(SimpleNamespace(status=403, reason="x"), "Missing Permissions"))
            return c

        g._novo_canal = com_move_quebrado
        rel = await estrutura.aplicar(g, _bp(g), b, simular=False, pausa=0)
        assert any("não consegui posicionar" in a for a in rel.avisos)

    com_banco(corpo)


def test_forum_nao_conta_como_mensagem_inicial_na_simulacao():
    async def corpo(b: Banco):
        g = _servidor()
        rel = await estrutura.aplicar(g, _bp(g), b, simular=True)
        assert rel.mensagens == ["servidores"]

    com_banco(corpo)


def test_forum_existente_e_reaproveitado_e_vincular_acha():
    async def corpo(b: Banco):
        g = _servidor()
        g._novo_canal("🌙˳⌡diário-de-sonhos", "forum", g.cat_b.id)
        plano = {a.chave: a for a in estrutura.planejar(estrutura.instantaneo_de(g), _bp(g))}
        assert plano["diario"].estado == "reaproveitar"
        assert await estrutura.vincular(g, _bp(g), b) >= 1 and await b.get_config_int("canal_diario")

    com_banco(corpo)


def test_guild_falso_sem_forum_nao_escondido_em_canal_publico():
    g = GuildFalso()
    assert not hasattr(g, "delete_channel")


class GuildComForum(GuildFalso):
    """Fórum que aceita `create_thread` e lembra dos posts (ativos), como o Discord."""

    async def create_forum(self, nome, *, category=None, **kw):
        c = await super().create_forum(nome, category=category, **kw)
        c.threads = []
        c.posts = []

        async def criar(*, name, embed, **k):
            t = SimpleNamespace(id=self._id(), name=name, owner_id=self.me.id)
            c.threads.append(t)
            c.posts.append((name, embed.description))
            return SimpleNamespace(thread=t, message=SimpleNamespace(id=t.id))

        async def arquivados(limit=25):
            return
            yield  # gerador vazio

        c.create_thread = criar
        c.archived_threads = arquivados
        return c


BP_FORUM = {
    "cargos": [{"chave": "dono", "nome": "Dono", "perms": "dono"}],
    "categorias": [{"chave": "sub", "nome": "SUBÚRBIO", "canais": [
        {"chave": "diario", "nome": "diário-de-sonhos", "tipo": "forum", "mensagem": {"titulo": "📖 Como usar o diário", "texto": "Um post por sonho."}},
        {"chave": "livre", "nome": "livre", "tipo": "forum", "mensagem": {"texto": "sem título: ignorada"}},
    ]}],
}


def test_forum_com_titulo_ganha_post_inicial_uma_vez_so_mesmo_com_banco_novo():
    async def corpo(b):
        g = GuildComForum()
        rel = await estrutura.aplicar(g, BP_FORUM, b, simular=False, pausa=0)
        diario = next(c for c in g.channels if c.name == "diário-de-sonhos")
        livre = next(c for c in g.channels if c.name == "livre")
        assert diario.posts == [("📖 Como usar o diário", "Um post por sonho.")] and livre.posts == [] and not rel.avisos
        assert await b.get_config_int("msg_diario") == diario.threads[0].id
        # outro caminho (script com banco temporário): vincular reconhece o post e a aplicação não repete
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            outro = Banco(os.path.join(d, "o.db"))
            await outro.conectar()
            try:
                g.me.id = g.me.id  # o post foi escrito pelo próprio bot
                await estrutura.vincular(g, BP_FORUM, outro)
                assert await outro.get_config_int("msg_diario") == diario.threads[0].id
                await estrutura.aplicar(g, BP_FORUM, outro, simular=False, pausa=0)
                assert len(diario.posts) == 1, "não duplica o post"
            finally:
                await outro.fechar()

    com_banco(corpo)


def test_simulacao_conta_post_de_forum_so_quando_tem_titulo():
    async def corpo(b):
        rel = await estrutura.aplicar(GuildComForum(), BP_FORUM, b, simular=True)
        assert rel.mensagens == ["diário-de-sonhos"]

    com_banco(corpo)
