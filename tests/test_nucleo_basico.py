"""Config, banco, personalidade, utilidades e moderação pura."""
import json
from collections import deque

import pytest

from nucleo import banco as modulo_banco
from nucleo import config, moderacao, personalidade, util
from nucleo.banco import Banco
from tests.fabrica import com_banco, escrever_personalidade

TOKEN_FALSO = "M" + "A" * 23 + "." + "B" * 6 + "." + "C" * 27  # só o formato; nenhum valor real


# ------------------------------------------------------------------ config
def test_config_lista_o_que_falta_sem_mostrar_valores():
    with pytest.raises(config.ConfigErro) as e:
        config.carregar({"DISCORD_TOKEN": "x" * 30})
    assert "GUILD_ID" in str(e.value) and "PROJETO" in str(e.value) and "x" * 10 not in str(e.value)


def test_config_valida_projeto_numeros_e_nao_vaza_no_repr():
    env = {"DISCORD_TOKEN": TOKEN_FALSO, "GUILD_ID": "123", "PROJETO": "istar", "DONO_IDS": "1, 2", "ANUBIS_URL": "https://x.test/", "ANUBIS_SEGREDO": "segredo-longo"}
    c = config.carregar(env)
    assert c.guild_id == 123 and c.dono_ids == {1, 2} and c.anubis_url == "https://x.test" and c.ponte_ligada and not c.ia_ligada
    assert TOKEN_FALSO not in repr(c) and "segredo-longo" not in repr(c)
    for ruim in ({"PROJETO": "outro"}, {"GUILD_ID": "abc"}, {"DONO_IDS": "a"}):
        with pytest.raises(config.ConfigErro):
            config.carregar({**env, **ruim})


def test_so_a_solaris_le_os_segredos_dos_outros_projetos():
    base = {"DISCORD_TOKEN": TOKEN_FALSO, "GUILD_ID": "1", "SEGREDO_ISTAR": "a" * 20, "SEGREDO_PCTC": "b" * 20}
    assert set(config.carregar({**base, "PROJETO": "anubis"}).segredos_projetos) == {"istar", "pctc"}
    assert config.carregar({**base, "PROJETO": "istar"}).segredos_projetos == {}


def test_mascarar_tira_segredo_e_token():
    txt = config.mascarar(f"erro com {TOKEN_FALSO} e segredo-xyz123", ["segredo-xyz123"])
    assert TOKEN_FALSO not in txt and "segredo-xyz123" not in txt and "***" in txt


# ------------------------------------------------------------------ banco
def test_banco_migra_e_guarda_config_auditoria_casos():
    async def corpo(b: Banco):
        assert await b.migrar() == len(modulo_banco.MIGRACOES)
        await b.set_config("canal_logs", 55)
        assert await b.get_config_int("canal_logs") == 55 and await b.get_config("nada", "padrao") == "padrao"
        await b.auditar("teste", 1, 2, "ok", "d")
        await b.auditar("teste", 1, 2, "resultado-invalido")  # valor ruim vira 'falha' e não levanta
        assert [r["resultado"] for r in await b.auditoria_recente(5)] == ["falha", "ok"]
        n = await b.caso_criar("aviso", 9, 1, "motivo")
        assert [c["numero"] for c in await b.casos_de(9)] == [n]

    com_banco(corpo)


def test_memoria_e_afinidade_sao_por_usuario_e_podem_ser_apagadas():
    async def corpo(b: Banco):
        for i in range(30):
            await b.memoria_gravar(10, 1, "u", f"msg{i}", maximo=24)
        await b.memoria_gravar(10, 2, "u", "da outra pessoa")
        assert len(await b.memoria_recente(10, 1, 100)) == 24  # corta no máximo
        assert [t for _, t in await b.memoria_recente(10, 2)] == ["da outra pessoa"]  # isolada por usuário
        assert await b.afinidade_somar(1, 50) == 20 and await b.afinidade_somar(1, -99) == -10  # limites
        assert await b.memoria_apagar_de(1) >= 25
        assert await b.memoria_recente(10, 1) == [] and await b.afinidade_de(1) == 0
        assert len(await b.memoria_recente(10, 2)) == 1

    com_banco(corpo)


# ------------------------------------------------------------------ personalidade
def test_personalidade_completa_carrega_e_escolhe_sem_repetir(tmp_path):
    p = personalidade.carregar(escrever_personalidade(tmp_path / "t"))
    assert p.nome == "Teste" and p.cor == 0xAABBCC
    a = p.escolher("saudacao", "animado", aleatorio=lambda: 0.0, nome="Ana")
    assert a == "saudacao-animado-1 Ana"
    assert p.escolher("saudacao", "animado", aleatorio=lambda: 0.0, evitar=a, nome="Ana") == "saudacao-animado-2 Ana"
    assert p.escolher("saudacao", "neutro", nome="Ana").startswith("saudacao-neutro")


def test_personalidade_incompleta_ou_perigosa_e_recusada(tmp_path):
    pasta = escrever_personalidade(tmp_path / "t")
    frases = json.loads((pasta / "frases.json").read_text(encoding="utf-8"))
    del frases["crise"]
    frases["saudacao"]["neutro"].append("oi @everyone")
    (pasta / "frases.json").write_text(json.dumps(frases), encoding="utf-8")
    with pytest.raises(personalidade.PersonalidadeErro) as e:
        personalidade.carregar(pasta)
    texto = " ".join(e.value.problemas)
    assert "crise" in texto and "menção em massa" in texto


def test_recarregar_troca_so_se_valida_e_mantem_a_antiga_se_quebrar(tmp_path):
    pasta = escrever_personalidade(tmp_path / "t", nome="Antes")
    repo = personalidade.Repositorio(pasta)
    escrever_personalidade(pasta, nome="Depois")
    assert repo.recarregar_se_mudou() and repo.atual.nome == "Depois"
    (pasta / "frases.json").write_text("{quebrado", encoding="utf-8")
    assert not repo.recarregar() and repo.atual.nome == "Depois" and repo.ultimo_erro


# ------------------------------------------------------------------ util e moderação pura
def test_parse_duracao():
    assert util.parse_duracao("10m") == 600 and util.parse_duracao("1h30m") == 5400 and util.parse_duracao("2 horas") == 7200
    assert util.parse_duracao("30 minutos") == 1800 and util.parse_duracao("1 hora e 30 minutos") == 5400 and util.parse_duracao("1d") == 86400
    assert util.parse_duracao("5s") is None  # menos de 10 s
    assert util.parse_duracao("29d") is None and util.parse_duracao("abc") is None and util.parse_duracao("10") is None
    assert util.formatar_duracao(5400) == "1h 30min"


def test_flood_e_mencoes():
    t, agora = deque(), 100.0
    assert not any(moderacao.avaliar_flood(t, agora + i * 0.5) for i in range(6))
    assert moderacao.avaliar_flood(t, agora + 3.0)  # 7ª em 3 s
    lento = deque()
    assert not any(moderacao.avaliar_flood(lento, i * 5.0) for i in range(30))  # uma a cada 5 s nunca dispara
    assert moderacao.excesso_de_mencoes(set(range(6))) and not moderacao.excesso_de_mencoes(set(range(5)))
