"""Ponte entre projetos: assinatura, validação de corpo, rotas da Solaris e cliente com disjuntor."""
import asyncio
import json
from contextlib import asynccontextmanager

import aiohttp
from aiohttp.test_utils import TestClient, TestServer

from nucleo import ponte, saude
from nucleo.banco import Banco
from tests.fabrica import com_banco

SEGREDOS = {"istar": "segredo-istar-" + "x" * 20, "pctc": "segredo-pctc-" + "y" * 20}
AGORA = 1_700_000_000.0


def assinado(projeto, dados, *, ts=None, nonce="ab" * 12, segredo=None):
    corpo = json.dumps(dados, separators=(",", ":"), sort_keys=True).encode()
    ts = int(AGORA) if ts is None else ts
    cab = {"X-Anubis-Projeto": projeto, "X-Anubis-Ts": str(ts), "X-Anubis-Nonce": nonce,
           "X-Anubis-Assinatura": ponte.assinar(segredo or SEGREDOS.get(projeto, "?"), projeto, ts, nonce, corpo), "Content-Type": "application/json"}
    return corpo, cab


# ------------------------------------------------------------------ puro
def test_assinatura_so_vale_para_o_mesmo_projeto_segredo_corpo_e_janela():
    corpo = b'{"a":1}'
    sig = ponte.assinar(SEGREDOS["istar"], "istar", 100, "n1", corpo)
    ok = lambda **kw: ponte.verificar(SEGREDOS, **{"projeto": "istar", "ts": 100, "nonce": "n1", "assinatura": sig, "corpo": corpo, "agora": 100.0, **kw})  # noqa: E731
    assert ok() == "ok"
    assert ok(corpo=b'{"a":2}') == "assinatura" and ok(nonce="n2") == "assinatura" and ok(projeto="pctc") == "assinatura"
    assert ok(projeto="vulpus") == "projeto_desconhecido" and ok(agora=100.0 + ponte.JANELA_S + 1) == "expirado"
    assert ok(assinatura="") == "assinatura"


def test_corpo_aceita_so_campos_permitidos_e_sem_dados_de_usuario():
    assert ponte.validar_corpo("heartbeat", {"versao": "1.0", "ping_ms": 40, "uptime_s": 9}) == {"versao": "1.0", "ping_ms": 40, "uptime_s": 9}
    assert ponte.validar_corpo("evento", {"tipo": "bot_online", "codigo": "ok", "detalhe": ""})["tipo"] == "bot_online"
    ruins = [
        ("heartbeat", {"versao": "1", "ping_ms": 1, "uptime_s": 1, "usuario_id": 5}),  # campo extra
        ("heartbeat", {"versao": "<@123>", "ping_ms": 1, "uptime_s": 1}),  # menção
        ("heartbeat", {"versao": "https://x.test", "ping_ms": 1, "uptime_s": 1}),  # link
        ("heartbeat", {"versao": "1", "ping_ms": -1, "uptime_s": 1}), ("heartbeat", {"versao": "1", "ping_ms": True, "uptime_s": 1}),
        ("heartbeat", {"versao": "x" * 81, "ping_ms": 1, "uptime_s": 1}), ("evento", {"tipo": "inventado", "codigo": "", "detalhe": ""}),
        ("evento", [1]), ("desconhecida", {}),
    ]
    for rota, dados in ruins:
        assert ponte.validar_corpo(rota, dados) is None, (rota, dados)


def test_estado_do_projeto_pelo_tempo_desde_o_ultimo_sinal():
    assert ponte.estado_de(0, AGORA) == "sem_sinal" and ponte.estado_de(int(AGORA) - 60, AGORA) == "online"
    assert ponte.estado_de(int(AGORA) - 200, AGORA) == "atrasado" and ponte.estado_de(int(AGORA) - 1000, AGORA) == "offline"


# ------------------------------------------------------------------ rotas
@asynccontextmanager
async def servidor(banco: Banco, relogio=lambda: AGORA):
    app = saude.criar_app({"projeto": "anubis", "versao": "t"}, pronto=lambda: True, rotas=ponte.criar_rotas(banco, SEGREDOS, relogio))
    async with TestClient(TestServer(app)) as c:
        yield c


def test_rotas_aceitam_assinado_e_recusam_o_resto():
    async def corpo(b: Banco):
        async with servidor(b) as c:
            dados = {"versao": "1.2.3", "ping_ms": 33, "uptime_s": 500}
            corpo_, cab = assinado("istar", dados)
            assert (await c.post("/anubis/v1/heartbeat", data=corpo_, headers=cab)).status == 200
            linha = await b.um("SELECT * FROM ponte_projetos WHERE projeto = 'istar'")
            assert linha["versao"] == "1.2.3" and linha["ping_ms"] == 33 and linha["ultimo_visto"] == int(AGORA)
            assert (await c.post("/anubis/v1/heartbeat", data=corpo_, headers=cab)).status == 409  # mesmo nonce = reenvio
            c2, h2 = assinado("istar", dados, nonce="cd" * 12, segredo="segredo-errado-qualquer")
            assert (await c.post("/anubis/v1/heartbeat", data=c2, headers=h2)).status == 401
            c3, h3 = assinado("istar", dados, nonce="ef" * 12, ts=int(AGORA) - 500)
            assert (await c.post("/anubis/v1/heartbeat", data=c3, headers=h3)).status == 401  # velho demais
            c4, h4 = assinado("vulpus", dados, nonce="01" * 12, segredo="x")
            assert (await c.post("/anubis/v1/heartbeat", data=c4, headers=h4)).status == 401  # projeto sem segredo na Solaris
            c5, h5 = assinado("istar", {**dados, "nome": "Ana"}, nonce="23" * 12)
            assert (await c.post("/anubis/v1/heartbeat", data=c5, headers=h5)).status == 422  # campo extra
            assert (await c.post("/anubis/v1/heartbeat", data=b"x" * 5000, headers=cab)).status == 413
            negados = await b.todos("SELECT * FROM auditoria WHERE acao = 'ponte_recusada'")
            assert len(negados) == 3 and all(r["resultado"] == "negado" for r in negados)
            assert (await b.um("SELECT COUNT(*) AS n FROM ponte_projetos"))["n"] == 1

    com_banco(corpo)


def test_evento_e_status_publico_sem_segredos():
    async def corpo(b: Banco):
        relogio = [AGORA]
        async with servidor(b, lambda: relogio[0]) as c:
            ev, cab = assinado("pctc", {"tipo": "erro_grave", "codigo": "db", "detalhe": "caiu"})
            assert (await c.post("/anubis/v1/evento", data=ev, headers=cab)).status == 200
            hb, cab = assinado("pctc", {"versao": "9", "ping_ms": 1, "uptime_s": 1}, nonce="99" * 12)
            await c.post("/anubis/v1/heartbeat", data=hb, headers=cab)
            r = await (await c.get("/anubis/v1/status")).text()
            estado = json.loads(r)["projetos"]
            assert {"projeto": "pctc", "estado": "online", "versao": "9"} in estado and {"projeto": "istar", "estado": "sem_sinal", "versao": ""} in estado
            assert all(s not in r for s in SEGREDOS.values())
            relogio[0] += 1000
            assert {"projeto": "pctc", "estado": "offline", "versao": "9"} in json.loads(await (await c.get("/anubis/v1/status")).text())["projetos"]
            assert (await b.um("SELECT tipo, projeto FROM ponte_eventos"))["tipo"] == "erro_grave"
            health = await (await c.get("/healthz")).json()
            assert health["ok"] and health["discord"]

    com_banco(corpo)


# ------------------------------------------------------------------ cliente
class RespostaFalsa:
    def __init__(self, status):
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class SessaoFalsa:
    def __init__(self, roteiro):
        self.roteiro, self.chamadas = list(roteiro), []

    def post(self, url, *, data, headers, timeout):
        self.chamadas.append((url, data, headers))
        passo = self.roteiro.pop(0) if self.roteiro else 200
        if isinstance(passo, Exception):
            raise passo
        return RespostaFalsa(passo)


def cliente(sessao, relogio=lambda: AGORA):
    async def sem_dormir(_):
        return None

    return ponte.ClientePonte("https://solaris.test/", "istar", SEGREDOS["istar"], "1.0", sessao=lambda: sessao, relogio=relogio, dormir=sem_dormir)


def test_cliente_assina_certo_e_usa_nonce_novo_a_cada_tentativa():
    async def corpo():
        s = SessaoFalsa([500, aiohttp.ClientConnectionError(), 200])
        c = cliente(s)
        assert await c.heartbeat(42, 100)
        assert len(s.chamadas) == 3 and s.chamadas[0][0] == "https://solaris.test/anubis/v1/heartbeat"
        nonces = {h["X-Anubis-Nonce"] for _, _, h in s.chamadas}
        assert len(nonces) == 3
        url, data, h = s.chamadas[-1]
        assert ponte.verificar(SEGREDOS, "istar", int(h["X-Anubis-Ts"]), h["X-Anubis-Nonce"], h["X-Anubis-Assinatura"], data, AGORA) == "ok"
        assert ponte.validar_corpo("heartbeat", json.loads(data))["ping_ms"] == 42

    asyncio.run(corpo())


def test_recusa_4xx_nao_e_repetida_e_disjuntor_abre_apos_5_falhas():
    async def corpo():
        agora = [AGORA]
        s = SessaoFalsa([401])
        c = cliente(s, lambda: agora[0])
        assert not await c.heartbeat(1, 1) and len(s.chamadas) == 1  # 401 não repete
        s.roteiro = [500] * 100
        for _ in range(4):
            assert not await c.heartbeat(1, 1)
        assert c.pausado  # 1 (401) + 4 falhas = 5 falhas seguidas
        antes = len(s.chamadas)
        assert not await c.heartbeat(1, 1) and len(s.chamadas) == antes  # pausado: nem tenta, nunca trava o bot
        agora[0] += 301
        s.roteiro = [200]
        assert await c.heartbeat(1, 1) and not c.pausado

    asyncio.run(corpo())


def test_evento_invalido_ou_com_link_nao_sai():
    async def corpo():
        s = SessaoFalsa([])
        c = cliente(s)
        assert not await c.evento("inventado") and s.chamadas == []
        assert await c.evento("erro_grave", "db", "veja https://x.test <@5>")
        dados = json.loads(s.chamadas[0][1])
        assert "http" not in dados["detalhe"] and "@" not in dados["detalhe"] and "<" not in dados["detalhe"]

    asyncio.run(corpo())


def test_cliente_e_servidor_juntos_de_verdade():
    async def corpo(b: Banco):
        async with servidor(b) as c:
            base = str(c.make_url("")).rstrip("/")
            async with aiohttp.ClientSession() as sessao:
                cli = ponte.ClientePonte(base, "pctc", SEGREDOS["pctc"], "3.1", sessao=lambda: sessao, relogio=lambda: AGORA)
                assert await cli.heartbeat(20, 60) and await cli.evento("bot_online", "pronto")
            assert (await b.um("SELECT versao FROM ponte_projetos WHERE projeto = 'pctc'"))["versao"] == "3.1"

    com_banco(corpo)
