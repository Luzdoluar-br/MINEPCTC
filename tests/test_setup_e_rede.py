"""/criarcanais, vínculo de estrutura já existente, mensagem do canal da rede e hash do blueprint."""
import asyncio
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from nucleo import estrutura, rede
from nucleo.banco import Banco
from nucleo.setup_servidor import SetupServidor
from tests.fabrica import GuildFalso, com_banco
from tests.test_estrutura import BP, servidor_vazio

BP_REDE = copy.deepcopy(BP)
BP_REDE["categorias"][0]["canais"].append(
    {"chave": "servidores", "funcao": "servidores", "nome": rede.NOME_CANAL_REDE, "visibilidade": "leitura", "aliases": ["servidores"], "mensagem": {"titulo": "Rede", "texto": "{rede}"}}
)


def test_o_texto_da_rede_lista_os_cinco_sem_convites_nem_nomes_de_pessoas():
    t = rede.texto_rede()
    assert rede.NOME_CANAL_REDE == "♊☏-servidores-☏♊"
    for nome in ("ANÚBIS", "SONHE", "PCTC", "VULPUS"):
        assert nome in t
    assert "ISTAR" not in t, "projeto oculto não aparece na lista pública"
    assert t.count("🟢 no ar") == 2 and t.count("🕯️ em breve") == 2, "só SONHE e VULPUS estão no ar por enquanto"
    assert "http" not in t and "discord.gg" not in t and "@" not in t


def test_hash_do_blueprint_e_estavel_e_muda_com_qualquer_alteracao():
    outro = copy.deepcopy(BP)
    assert estrutura.hash_blueprint(BP) == estrutura.hash_blueprint(outro)
    outro["categorias"][0]["canais"][0]["topico"] = "mudou"
    assert estrutura.hash_blueprint(BP) != estrutura.hash_blueprint(outro)


def test_a_variavel_rede_vira_a_lista_na_mensagem_inicial():
    async def corpo(b: Banco):
        g = servidor_vazio()
        await estrutura.aplicar(g, BP_REDE, b, simular=False, pausa=0, variaveis={"rede": rede.texto_rede()})
        canal = next(c for c in g.channels if c.name == rede.NOME_CANAL_REDE)
        embed = canal.send.await_args.kwargs["embed"]
        assert "{rede}" not in embed.description and "SONHE" in embed.description and "VULPUS" in embed.description
        assert canal.send.await_args.kwargs["allowed_mentions"].everyone is False
        assert await b.get_config_int("canal_servidores") == canal.id

    com_banco(corpo)


def test_vincular_acha_o_que_ja_existe_grava_os_ids_e_nao_cria_nada(tmp_path):
    async def corpo(b: Banco):
        g = servidor_vazio()
        await estrutura.aplicar(g, BP_REDE, b, simular=False, pausa=0)
        esperado = {c: await b.get_config_int(c) for c in ("canal_boas_vindas", "canal_logs", "canal_servidores", "cargo_dono", "cargo_membro", "categoria_equipe")}
        assert all(esperado.values())
        # banco novo, mesmo servidor: é o caso do bot que sobe na Railway depois de o servidor ser montado
        b2 = Banco(str(tmp_path / "novo.db"))
        await b2.conectar()
        try:
            antes = (len(g.channels), len(g.roles), sum(c.send.await_count for c in g.channels))
            n = await estrutura.vincular(g, BP_REDE, b2)
            assert (len(g.channels), len(g.roles), sum(c.send.await_count for c in g.channels)) == antes, "vincular só lê"
            assert n >= len(esperado)
            for chave, valor in esperado.items():
                assert await b2.get_config_int(chave) == valor, chave
        finally:
            await b2.fechar()

    com_banco(corpo)


def test_vincular_reconhece_a_mensagem_inicial_ja_postada_para_nao_repostar(tmp_path):
    """Servidor montado por script local e bot novo na Railway: o /criarcanais do bot não pode duplicar regras e lista da rede."""
    async def corpo(b: Banco):
        g = servidor_vazio()
        await estrutura.aplicar(g, BP_REDE, b, simular=False, pausa=0, variaveis={"rede": rede.texto_rede()})
        canal = next(c for c in g.channels if c.name == rede.NOME_CANAL_REDE)
        postada = SimpleNamespace(id=4321, author=g.me, embeds=[SimpleNamespace(title="Rede")])

        async def historico(limit=0):
            for m in (SimpleNamespace(id=1, author=SimpleNamespace(id=5), embeds=[]), postada):
                yield m

        canal.history = historico
        b2 = Banco(str(tmp_path / "bot_novo.db"))
        await b2.conectar()
        try:
            await estrutura.vincular(g, BP_REDE, b2)
            assert await b2.get_config_int("msg_servidores") == 4321
            antes = canal.send.await_count
            await estrutura.aplicar(g, BP_REDE, b2, simular=False, pausa=0, variaveis={"rede": rede.texto_rede()})
            assert canal.send.await_count == antes, "não reposta a mensagem que já existe"
        finally:
            await b2.fechar()

    com_banco(corpo)


def test_vincular_sem_acesso_ao_historico_segue_sem_quebrar():
    async def corpo(b: Banco):
        g = servidor_vazio()
        await estrutura.aplicar(g, BP_REDE, b, simular=False, pausa=0)
        canal = next(c for c in g.channels if c.name == rede.NOME_CANAL_REDE)

        def historico(limit=0):
            raise discord.Forbidden(SimpleNamespace(status=403, reason="x"), "Missing Access")

        canal.history = historico
        await b.executar("DELETE FROM config WHERE chave LIKE 'msg_%'")
        assert await estrutura.vincular(g, BP_REDE, b) > 0
        assert await b.get_config("msg_servidores") == ""

    com_banco(corpo)


def test_vincular_ignora_o_que_nao_existe():
    async def corpo(b: Banco):
        g = GuildFalso()
        assert await estrutura.vincular(g, BP_REDE, b) == 0
        assert await b.get_config("canal_logs") == ""

    com_banco(corpo)


# ------------------------------------------------------------------ /criarcanais
def _inter(g, usuario_id=1):
    return SimpleNamespace(
        guild=g, user=SimpleNamespace(id=usuario_id),
        response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock(), is_done=lambda: False),
        followup=SimpleNamespace(send=AsyncMock()),
    )


def _cog(b, g, blueprint=BP_REDE, guild_id=None):
    bot = SimpleNamespace(banco=b, blueprint=blueprint, cfg=SimpleNamespace(guild_id=guild_id or g.id))
    return SetupServidor(bot)


def _textos(inter) -> str:
    chamadas = inter.response.send_message.await_args_list + inter.followup.send.await_args_list
    return " ".join(str(c.args[0]) if c.args else "" for c in chamadas)


def test_criarcanais_so_simula_por_padrao_e_nao_marca_como_configurado():
    async def corpo(b: Banco):
        g = servidor_vazio()
        antes = len(g.channels)
        inter = _inter(g)
        await _cog(b, g).aplicar.callback(_cog(b, g), inter)
        assert len(g.channels) == antes and await b.get_config("estrutura_hash") == ""
        assert "SIMULAÇÃO" in _textos(inter) and "simular:False" in _textos(inter)

    com_banco(corpo)


def test_criarcanais_de_verdade_cria_configura_e_marca_o_hash():
    async def corpo(b: Banco):
        g = servidor_vazio()
        cog = _cog(b, g)
        inter = _inter(g)
        await cog.aplicar.callback(cog, inter, simular=False)
        assert await b.get_config_int("canal_logs") and await b.get_config_int("canal_servidores") and await b.get_config_int("cargo_membro")
        assert await b.get_config("estrutura_hash") == estrutura.hash_blueprint(BP_REDE)
        assert "sem precisar de /setup" in _textos(inter)
        assert (await b.todos("SELECT acao, resultado FROM auditoria WHERE acao = 'criarcanais'"))[0]["resultado"] == "ok"

    com_banco(corpo)


def test_criarcanais_recusa_servidor_errado_e_respeita_o_desativar():
    async def corpo(b: Banco):
        g = servidor_vazio()
        errado = _cog(b, g, guild_id=777)
        inter = _inter(g)
        await errado.aplicar.callback(errado, inter, simular=False)
        assert len(g.channels) == 4 and "GUILD_ID" in _textos(inter)
        cog = _cog(b, g)
        await b.set_config("criarcanais_ligado", "0")
        inter2 = _inter(g)
        await cog.aplicar.callback(cog, inter2, simular=False)
        assert len(g.channels) == 4 and "desativado" in _textos(inter2)
        await cog.ativar.callback(cog, _inter(g))
        assert await b.get_config("criarcanais_ligado") == "1"
        await cog.desativar.callback(cog, _inter(g))
        assert await b.get_config("criarcanais_ligado") == "0"

    com_banco(corpo)


def test_criarcanais_sem_blueprint_avisa_e_nao_quebra():
    async def corpo(b: Banco):
        g = servidor_vazio()
        cog = _cog(b, g, blueprint=None)
        inter = _inter(g)
        await cog.aplicar.callback(cog, inter, simular=False)
        assert "blueprint" in _textos(inter)

    com_banco(corpo)


def test_criarcanais_explica_quando_o_discord_recusa_e_nao_derruba():
    async def corpo(b: Banco):
        g = servidor_vazio()
        g.create_role = AsyncMock(side_effect=discord.Forbidden(SimpleNamespace(status=403, reason="x"), "Missing Permissions"))
        cog = _cog(b, g)
        inter = _inter(g)
        await cog.aplicar.callback(cog, inter, simular=False)
        assert "rode de novo" in _textos(inter) and await b.get_config("estrutura_hash") == ""

    com_banco(corpo)


def test_todos_os_comandos_do_criarcanais_exigem_o_dono():
    cog = SetupServidor(SimpleNamespace())
    for nome in ("aplicar", "desativar", "ativar"):
        assert getattr(cog, nome).checks, f"/criarcanais {nome} sem check de dono"
