"""Subida do bot: falhas de configuração explicadas sem vazar segredo, intents privilegiados negados, vínculo da estrutura no primeiro boot e tratamento de erro de comando."""
import asyncio
import json
import logging
import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
from discord import app_commands

from nucleo import bot_base, estrutura
from nucleo import config as cfgmod
from tests.test_estrutura import BP, servidor_vazio

RAIZ = Path(__file__).resolve().parent.parent
# token sintético montado em pedaços: tem a forma de um token do Discord e não é de ninguém
TOKEN = "M" + "a" * 23 + "." + "b" * 6 + "." + "c" * 27


def _ambiente(tmp_path, **extra):
    env = {"DISCORD_TOKEN": TOKEN, "GUILD_ID": "123", "PROJETO": "anubis", "DATA_DIR": str(tmp_path / "dados")}
    env.update(extra)
    return env


@pytest.fixture
def raiz_bot(tmp_path):
    destino = tmp_path / "bot"
    shutil.copytree(RAIZ / "bot", destino, ignore=shutil.ignore_patterns("__pycache__"))
    return destino


def _limpar_env(monkeypatch):
    for n in ("DISCORD_TOKEN", "GUILD_ID", "PROJETO", "DATA_DIR", "DONO_IDS", "ANUBIS_URL", "ANUBIS_SEGREDO", "IA_PROVEDOR", "IA_API_KEY", "PORT"):
        monkeypatch.delenv(n, raising=False)


def test_sem_variaveis_o_bot_explica_o_que_falta_e_sai_com_codigo_2(monkeypatch, raiz_bot, capsys):
    _limpar_env(monkeypatch)
    with pytest.raises(SystemExit) as e:
        bot_base.executar(raiz_bot)
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert "DISCORD_TOKEN" in err and "GUILD_ID" in err and "PROJETO" in err


def test_o_erro_de_configuracao_nunca_mostra_o_valor_do_token(monkeypatch, raiz_bot, capsys):
    _limpar_env(monkeypatch)
    for k, v in _ambiente(raiz_bot.parent, PROJETO="inexistente").items():
        monkeypatch.setenv(k, v)
    with pytest.raises(SystemExit) as e:
        bot_base.executar(raiz_bot)
    assert e.value.code == 2 and TOKEN not in capsys.readouterr().err


def test_personalidade_quebrada_falha_cedo_com_codigo_2(monkeypatch, raiz_bot, capsys):
    _limpar_env(monkeypatch)
    for k, v in _ambiente(raiz_bot.parent).items():
        monkeypatch.setenv(k, v)
    nome = json.loads((raiz_bot / "projeto.json").read_text(encoding="utf-8"))["personalidade"]
    (raiz_bot / "personalidades" / nome / "frases.json").write_text("{}", encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        bot_base.executar(raiz_bot)
    assert e.value.code == 2 and "Não consegui iniciar" in capsys.readouterr().err


def test_token_recusado_sai_com_codigo_3(monkeypatch, raiz_bot):
    _limpar_env(monkeypatch)
    for k, v in _ambiente(raiz_bot.parent).items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(bot_base.AnubisBot, "run", lambda self, *a, **k: (_ for _ in ()).throw(discord.LoginFailure("improper token")))
    with pytest.raises(SystemExit) as e:
        bot_base.executar(raiz_bot)
    assert e.value.code == 3


def test_intents_privilegiados_negados_sobe_de_novo_sem_eles_e_avisa(monkeypatch, raiz_bot):
    _limpar_env(monkeypatch)
    for k, v in _ambiente(raiz_bot.parent).items():
        monkeypatch.setenv(k, v)
    tentativas = []

    def run(self, *a, **k):
        tentativas.append((self.intents.members, self.intents.message_content, list(self.problemas_de_inicio)))
        if len(tentativas) == 1:
            raise discord.PrivilegedIntentsRequired(None)

    monkeypatch.setattr(bot_base.AnubisBot, "run", run)
    bot_base.executar(raiz_bot)
    assert [t[:2] for t in tentativas] == [(True, True), (False, False)]
    assert not tentativas[0][2] and "intents privilegiados negados" in tentativas[1][2][0]


def test_filtro_de_log_mascara_token_e_segredo_ate_em_excecao():
    f = bot_base.MascaraSegredos(["segredo-da-ponte-123"])
    try:
        raise RuntimeError(f"falhou com {TOKEN}")
    except RuntimeError:
        import sys

        r = logging.LogRecord("x", logging.ERROR, __file__, 1, "usando %s e segredo-da-ponte-123", (TOKEN,), sys.exc_info())
    assert f.filter(r)
    assert TOKEN not in r.msg and "segredo-da-ponte-123" not in r.msg and "***" in r.msg
    assert r.exc_info is None and TOKEN not in (r.exc_text or "")


def _bot(tmp_path, raiz_bot):
    cfg = cfgmod.carregar(_ambiente(tmp_path))
    meta = json.loads((raiz_bot / "projeto.json").read_text(encoding="utf-8"))
    return bot_base.AnubisBot(cfg, meta, raiz_bot, intents=discord.Intents.none())


def test_o_blueprint_do_projeto_carrega_no_bot_e_o_hash_e_estavel(tmp_path, raiz_bot):
    async def corpo():
        bot = _bot(tmp_path, raiz_bot)
        bot.blueprint = estrutura.carregar_blueprint(raiz_bot / "blueprint.json")
        assert estrutura.hash_blueprint(bot.blueprint) == estrutura.hash_blueprint(estrutura.carregar_blueprint(raiz_bot / "blueprint.json"))

    asyncio.run(corpo())


def test_primeiro_boot_vincula_a_estrutura_uma_vez_so(tmp_path, raiz_bot):
    async def corpo():
        bot = _bot(tmp_path, raiz_bot)
        await bot.banco.conectar()
        try:
            g = servidor_vazio()
            g.id = 123
            # servidor montado antes por outro caminho (ex.: script local), banco do bot vazio
            outro = bot.banco.__class__(str(tmp_path / "outro.db"))
            await outro.conectar()
            await estrutura.aplicar(g, BP, outro, simular=False, pausa=0)
            await outro.fechar()
            bot.blueprint = BP
            bot.get_guild = lambda i: g if i == 123 else None
            await bot._vincular_estrutura()
            assert await bot.banco.get_config_int("canal_logs") and await bot.banco.get_config_int("cargo_dono")
            assert await bot.banco.get_config("estrutura_hash") == estrutura.hash_blueprint(BP)
            await bot.banco.set_config("canal_logs", 1)  # marca para provar que a segunda chamada não refaz o vínculo
            await bot._vincular_estrutura()
            assert await bot.banco.get_config_int("canal_logs") == 1
        finally:
            await bot.banco.fechar()

    asyncio.run(corpo())


def test_vinculo_com_falha_vira_problema_de_inicio_e_nao_derruba(tmp_path, raiz_bot):
    async def corpo():
        bot = _bot(tmp_path, raiz_bot)
        await bot.banco.conectar()
        try:
            g = servidor_vazio()
            g.id = 123
            g.channels = None  # quebra a leitura do servidor
            bot.blueprint, bot.get_guild = BP, (lambda i: g)
            await bot._vincular_estrutura()
            assert any("vincular" in p for p in bot.problemas_de_inicio)
        finally:
            await bot.banco.fechar()

    asyncio.run(corpo())


def _inter(comando="x"):
    return SimpleNamespace(
        command=SimpleNamespace(qualified_name=comando), user=SimpleNamespace(id=7),
        response=SimpleNamespace(is_done=lambda: False, send_message=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()),
    )


def test_erro_de_comando_responde_no_jeito_do_bot_e_audita_so_o_inesperado(tmp_path, raiz_bot):
    async def corpo():
        bot = _bot(tmp_path, raiz_bot)
        await bot.banco.conectar()
        try:
            negado = _inter("banir")
            await bot.erro_de_comando(negado, app_commands.CheckFailure("sem_permissao"))
            texto, kw = negado.response.send_message.await_args.args[0], negado.response.send_message.await_args.kwargs
            assert texto and kw["ephemeral"] is True
            assert not await bot.banco.todos("SELECT 1 FROM auditoria WHERE acao LIKE 'erro:%'")
            quebrou = _inter("sugerir")
            await bot.erro_de_comando(quebrou, app_commands.AppCommandError("boom com " + TOKEN))
            assert TOKEN not in str(quebrou.response.send_message.await_args)
            linha = (await bot.banco.todos("SELECT acao, resultado, detalhe FROM auditoria WHERE acao = 'erro:sugerir'"))[0]
            assert linha["resultado"] == "falha" and TOKEN not in str(dict(linha))
            demora = _inter("anunciar")
            await bot.erro_de_comando(demora, app_commands.CommandOnCooldown(app_commands.Cooldown(1, 10.0), 4.2))
            assert "4s" in demora.response.send_message.await_args.args[0]
            fechada = _inter("x")
            fechada.response = SimpleNamespace(is_done=lambda: True, send_message=AsyncMock())
            fechada.followup.send = AsyncMock(side_effect=discord.HTTPException(SimpleNamespace(status=500, reason="x"), "x"))
            await bot.erro_de_comando(fechada, app_commands.CheckFailure("x"))  # falha ao responder não pode propagar
        finally:
            await bot.banco.fechar()

    asyncio.run(corpo())
