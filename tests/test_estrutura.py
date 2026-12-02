"""Estrutura do servidor: validação do blueprint, planejamento puro e aplicação idempotente que nunca apaga."""
import asyncio

import discord
import pytest

from nucleo import estrutura
from nucleo.banco import Banco
from tests.fabrica import GuildFalso, com_banco

BP = {
    "versao": 1,
    "cargos": [
        {"chave": "dono", "nome": "👑 Dono", "perms": "dono", "exibir": True},
        {"chave": "guardiao", "nome": "🛡️ Guardião", "perms": "guardiao"},
        {"chave": "moderador", "nome": "⚙️ Moderador", "perms": "moderador"},
        {"chave": "membro", "nome": "Membro", "perms": "membro"},
        {"chave": "silenciado", "nome": "🔇 Silenciado", "perms": "silenciado"},
    ],
    "categorias": [
        {"chave": "recepcao", "nome": "RECEPÇÃO", "visibilidade": "publica", "adotar": ["Canais de Texto"], "canais": [
            {"chave": "boas_vindas", "nome": "boas-vindas", "funcao": "boas_vindas", "visibilidade": "leitura", "topico": "Quem chega", "mensagem": {"titulo": "Oi", "texto": "Bem-vindo"}},
            {"chave": "conversa", "nome": "conversa", "aliases": ["geral"], "funcao": "conversa"},
        ]},
        {"chave": "voz", "nome": "VOZ", "adotar": ["Canais de Voz"], "canais": [{"chave": "sala", "nome": "Sala", "tipo": "voz", "aliases": ["Geral"]}]},
        {"chave": "equipe", "nome": "EQUIPE", "visibilidade": "equipe", "canais": [{"chave": "logs", "nome": "logs", "funcao": "logs"}]},
    ],
}


def servidor_vazio():
    g = GuildFalso()
    cat_t = g._novo_canal("Canais de Texto", "categoria")
    cat_v = g._novo_canal("Canais de Voz", "categoria")
    g._novo_canal("geral", "texto", cat_t.id)
    g._novo_canal("Geral", "voz", cat_v.id)
    return g


def test_normalizar_nome_ignora_emoji_acento_e_simbolo():
    assert estrutura.normalizar_nome("🌾˳⌡Boas-Vindas!") == "boasvindas" == estrutura.normalizar_nome("boas vindas")
    assert estrutura.normalizar_nome("Ação") == "acao"
    # nomes com letras matemáticas espaçadas, como as categorias do SONHE
    assert estrutura.normalizar_nome("𝗗 𝗘 𝗦 𝗣 𝗘 𝗥 𝗧 𝗔 𝗥") == "despertar" == estrutura.normalizar_nome("Despertar")
    assert estrutura.normalizar_nome("🌾˳⌡𝗗𝗘𝗦𝗣𝗘𝗥𝗧𝗔𝗥") == "despertar"


def test_blueprint_valido_passa_e_os_ruins_sao_recusados():
    assert estrutura.validar_blueprint(BP) == []
    import copy

    ruim = copy.deepcopy(BP)
    ruim["categorias"][0]["canais"][1]["chave"] = "boas_vindas"  # repetida
    ruim["categorias"][0]["visibilidade"] = "secreta"
    ruim["cargos"][0]["perms"] = "administrador"
    ruim["categorias"][2]["canais"][0]["mensagem"] = {"texto": "x" * 5000}
    texto = " ".join(estrutura.validar_blueprint(ruim))
    assert "repetida" in texto and "visibilidade inválida" in texto and "preset 'administrador'" in texto and "longa demais" in texto
    sem_equipe = {**BP, "cargos": [c for c in BP["cargos"] if c["chave"] not in ("dono", "guardiao", "moderador")]}
    assert "não há cargo de equipe" in " ".join(estrutura.validar_blueprint(sem_equipe))


def test_nenhum_preset_tem_administrador():
    for nome in estrutura.PRESETS:
        assert not estrutura.permissoes_de(nome).administrator, nome


def test_planejamento_adota_categorias_padrao_e_reaproveita_canais():
    g = servidor_vazio()
    plano = {(a.tipo, a.chave): a for a in estrutura.planejar(estrutura.instantaneo_de(g), BP)}
    assert plano[("categoria", "recepcao")].estado == "adotar" and plano[("categoria", "voz")].estado == "adotar"
    assert plano[("categoria", "equipe")].estado == "criar"
    assert plano[("canal", "conversa")].estado == "reaproveitar" and plano[("canal", "sala")].estado == "reaproveitar"  # "geral" e "Geral" reaproveitados
    assert plano[("canal", "boas_vindas")].estado == "criar" and all(plano[("cargo", c["chave"])].estado == "criar" for c in BP["cargos"])


def test_simular_nao_cria_nada():
    async def corpo(b: Banco):
        g = servidor_vazio()
        antes = (len(g.channels), len(g.roles))
        rel = await estrutura.aplicar(g, BP, b, simular=True)
        assert rel.simulado and (len(g.channels), len(g.roles)) == antes and "SIMULAÇÃO" in rel.texto()
        assert await b.get_config("canal_logs") == ""

    com_banco(corpo)


def test_aplicar_cria_o_que_falta_guarda_ids_e_a_segunda_rodada_nao_muda_nada():
    async def corpo(b: Banco):
        g = servidor_vazio()
        geral = next(c for c in g.channels if c.name == "geral")
        rel = await estrutura.aplicar(g, BP, b, simular=False, pausa=0)
        nomes = {c.name for c in g.channels}
        assert {"RECEPÇÃO", "VOZ", "EQUIPE", "boas-vindas", "logs"} <= nomes and "Canais de Texto" not in nomes  # categorias adotadas foram renomeadas
        assert len([c for c in g.channels if c.name == "geral"]) == 1 and len([c for c in g.channels if c.name == "Geral"]) == 1 and not geral.edit.await_count  # canal existente intocado
        assert len({r.name for r in g.roles}) == len(g.roles) and len(g.roles) == 1 + len(BP["cargos"])
        for chave in ("canal_boas_vindas", "canal_conversa", "canal_logs", "cargo_dono", "cargo_guardiao", "cargo_membro", "categoria_equipe"):
            assert await b.get_config_int(chave), chave
        assert (await b.get_config_int("canal_conversa")) == geral.id  # a função aponta para o canal reaproveitado
        assert await b.get_config_int("msg_boas_vindas")
        g.edit_role_positions.assert_awaited()  # cargos ordenados abaixo do bot
        # ---- segunda rodada: idempotente
        n_canais, n_cargos = len(g.channels), len(g.roles)
        boas = next(c for c in g.channels if c.name == "boas-vindas")
        envios = boas.send.await_count
        rel2 = await estrutura.aplicar(g, BP, b, simular=False, pausa=0)
        assert (len(g.channels), len(g.roles)) == (n_canais, n_cargos) and not rel2.criados
        assert boas.send.await_count == envios == 1  # a mensagem inicial não é repostada
        assert rel.criados

    com_banco(corpo)


def test_aplicar_nunca_apaga_nem_mexe_em_canal_que_ja_existia():
    async def corpo(b: Banco):
        g = servidor_vazio()
        outro = g._novo_canal("canal-do-dono", "texto")
        antes = list(g.channels)
        await estrutura.aplicar(g, BP, b, simular=False, pausa=0)
        assert all(c in g.channels for c in antes) and not outro.edit.await_count and not outro.send.await_count
        assert not hasattr(g, "delete_channel")

    com_banco(corpo)


def test_blueprint_invalido_nao_aplica(tmp_path):
    async def corpo(b: Banco):
        g = servidor_vazio()
        with pytest.raises(ValueError):
            await estrutura.aplicar(g, {"cargos": [{"chave": "x", "nome": "x", "perms": "inexistente"}], "categorias": []}, b, simular=False)
        assert len(g.roles) == 1

    com_banco(corpo)


def test_sobreposicoes_por_visibilidade():
    g = GuildFalso()
    cargos = {c["chave"]: g._role(c["nome"]) for c in BP["cargos"]}
    equipe = estrutura.sobreposicoes("equipe", "texto", g, cargos)
    assert equipe[g.default_role].view_channel is False and equipe[cargos["moderador"]].view_channel is True and cargos["silenciado"] not in equipe
    leitura = estrutura.sobreposicoes("leitura", "texto", g, cargos)
    assert leitura[g.default_role].send_messages is False and leitura[cargos["guardiao"]].send_messages is True
    assert leitura[cargos["silenciado"]].send_messages is False
    publica = estrutura.sobreposicoes("publica", "voz", g, cargos)
    assert g.default_role not in publica and publica[cargos["silenciado"]].speak is False and g.me not in publica
    # o @everyone barrado vale para o bot também: ele precisa de permissão própria para ver a equipe e postar no canal só de leitura
    assert equipe[g.me].view_channel is True and equipe[g.me].send_messages is True
    assert leitura[g.me].send_messages is True and leitura[g.me].embed_links is True
    membros = estrutura.sobreposicoes("membros", "texto", g, cargos)
    assert membros[g.default_role].view_channel is False and membros[cargos["membro"]].view_channel is True
