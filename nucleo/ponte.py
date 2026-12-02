"""Ponte entre os projetos: assinatura HMAC-SHA256, cliente com disjuntor e rotas da Solaris.
Só circulam STATUS e EVENTOS DE OPERAÇÃO em campos de uma lista fixa. Nunca nome, id de usuário, mensagem ou conteúdo de comunidade."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from typing import Any, Callable, Mapping

import aiohttp
from aiohttp import web

from .banco import Banco

log = logging.getLogger("anubis.ponte")

JANELA_S = 120  # mensagem mais velha que isso é recusada
LIMITE_CORPO = 2048
CAMPOS: dict[str, dict[str, type]] = {
    "heartbeat": {"versao": str, "ping_ms": int, "uptime_s": int},
    "evento": {"tipo": str, "codigo": str, "detalhe": str},
}
TIPOS_EVENTO = {"bot_online", "bot_offline", "erro_grave", "alerta_raid", "sincronizacao_falhou"}
_PERIGOSO = re.compile(r"[@<>]|https?:|discord\.gg", re.I)


def assinar(segredo: str, projeto: str, ts: int, nonce: str, corpo: bytes) -> str:
    base = f"{projeto}.{ts}.{nonce}.".encode() + corpo
    return hmac.new(segredo.encode(), base, hashlib.sha256).hexdigest()


def verificar(segredos: Mapping[str, str], projeto: str, ts: int, nonce: str, assinatura: str, corpo: bytes, agora: float) -> str:
    """'ok' ou o motivo da recusa (projeto_desconhecido, expirado, assinatura)."""
    segredo = segredos.get(projeto)
    if not segredo:
        return "projeto_desconhecido"
    if abs(agora - ts) > JANELA_S:
        return "expirado"
    esperado = assinar(segredo, projeto, ts, nonce, corpo)
    return "ok" if hmac.compare_digest(esperado, assinatura or "") else "assinatura"


def validar_corpo(rota: str, dados: Any) -> dict | None:
    """Só aceita as chaves permitidas, com tipo certo e tamanho curto. Qualquer coisa a mais recusa tudo."""
    modelo = CAMPOS.get(rota)
    if modelo is None or not isinstance(dados, dict) or set(dados) - set(modelo):
        return None
    limpo: dict = {}
    for chave, tipo in modelo.items():
        valor = dados.get(chave, 0 if tipo is int else "")
        if tipo is int:
            if isinstance(valor, bool) or not isinstance(valor, int) or not 0 <= valor <= 10**9:
                return None
        else:
            if not isinstance(valor, str) or len(valor) > 80 or _PERIGOSO.search(valor):
                return None
        limpo[chave] = valor
    if rota == "evento" and limpo["tipo"] not in TIPOS_EVENTO:
        return None
    return limpo


def estado_de(ultimo_visto: int, agora: float) -> str:
    if not ultimo_visto:
        return "sem_sinal"
    idade = agora - ultimo_visto
    return "online" if idade < 150 else "atrasado" if idade < 420 else "offline"


class ClientePonte:
    """Envia heartbeat e eventos à Solaris. Nunca levanta erro e nunca trava o bot: timeout curto, 3 tentativas e disjuntor de 5 min."""

    def __init__(self, url: str, projeto: str, segredo: str, versao: str, *, sessao: Callable[[], aiohttp.ClientSession],
                 relogio: Callable[[], float] = time.time, dormir: Callable = asyncio.sleep):
        self.url, self.projeto, self._segredo, self.versao = url.rstrip("/"), projeto, segredo, versao
        self._sessao, self._relogio, self._dormir = sessao, relogio, dormir
        self.falhas_seguidas, self.pausado_ate = 0, 0.0
        self.ultimo_ok = 0.0

    @property
    def pausado(self) -> bool:
        return self._relogio() < self.pausado_ate

    async def _enviar(self, rota: str, dados: dict) -> bool:
        if not self.url or not self._segredo or self.pausado:
            return False
        corpo = json.dumps(dados, separators=(",", ":"), sort_keys=True).encode()
        for tentativa in range(3):
            ts, nonce = int(self._relogio()), secrets.token_hex(12)  # nonce novo a cada tentativa: a Solaris recusa reenvio
            cab = {
                "Content-Type": "application/json", "X-Anubis-Projeto": self.projeto, "X-Anubis-Ts": str(ts),
                "X-Anubis-Nonce": nonce, "X-Anubis-Assinatura": assinar(self._segredo, self.projeto, ts, nonce, corpo),
            }
            try:
                async with self._sessao().post(f"{self.url}/anubis/v1/{rota}", data=corpo, headers=cab, timeout=aiohttp.ClientTimeout(total=5)) as r:
                    if r.status == 200:
                        self.falhas_seguidas, self.ultimo_ok = 0, self._relogio()
                        return True
                    if 400 <= r.status < 500 and r.status != 429:
                        log.warning("Solaris recusou %s (HTTP %s)", rota, r.status)
                        break  # recusa de verdade: repetir não adianta
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
                log.info("ponte: falha de rede em %s (%s)", rota, type(e).__name__)
            if tentativa < 2:
                await self._dormir(1 + tentativa)
        self.falhas_seguidas += 1
        if self.falhas_seguidas >= 5:
            self.pausado_ate, self.falhas_seguidas = self._relogio() + 300, 0
            log.warning("ponte: 5 falhas seguidas, pausada por 5 minutos")
        return False

    async def heartbeat(self, ping_ms: int, uptime_s: int) -> bool:
        return await self._enviar("heartbeat", {"versao": self.versao[:80], "ping_ms": max(0, min(int(ping_ms), 10**6)), "uptime_s": max(0, int(uptime_s))})

    async def evento(self, tipo: str, codigo: str = "", detalhe: str = "") -> bool:
        if tipo not in TIPOS_EVENTO:
            return False
        limpo = lambda s: _PERIGOSO.sub("", s)[:80]  # noqa: E731
        return await self._enviar("evento", {"tipo": tipo, "codigo": limpo(codigo), "detalhe": limpo(detalhe)})


def criar_rotas(banco: Banco, segredos: Mapping[str, str], relogio: Callable[[], float] = time.time) -> list[web.RouteDef]:
    """Rotas da Solaris. Resposta de erro é sempre genérica (não diz qual checagem falhou além do código)."""
    ultimo_prune = [0.0]

    async def autenticar(request: web.Request, rota: str) -> tuple[str, dict] | web.Response:
        if request.content_length is None or request.content_length > LIMITE_CORPO:
            return web.json_response({"erro": "corpo"}, status=413)
        corpo = await request.read()
        try:
            ts = int(request.headers.get("X-Anubis-Ts", ""))
        except ValueError:
            return web.json_response({"erro": "ts"}, status=400)
        projeto = request.headers.get("X-Anubis-Projeto", "")
        nonce = request.headers.get("X-Anubis-Nonce", "")
        agora = relogio()
        resultado = verificar(segredos, projeto, ts, nonce, request.headers.get("X-Anubis-Assinatura", ""), corpo, agora)
        if resultado != "ok" or not re.fullmatch(r"[0-9a-f]{16,64}", nonce):
            await banco.auditar("ponte_recusada", projeto[:20] or "?", "", "negado", resultado if resultado != "ok" else "nonce")
            return web.json_response({"erro": "nao_autorizado"}, status=401)
        try:
            dados = validar_corpo(rota, json.loads(corpo or b"{}"))
        except ValueError:
            dados = None
        if dados is None:
            return web.json_response({"erro": "corpo_invalido"}, status=422)
        if agora - ultimo_prune[0] > 300:
            ultimo_prune[0] = agora
            await banco.executar("DELETE FROM ponte_nonces WHERE ts < ?", (int(agora) - 3 * JANELA_S,))
        try:
            await banco.executar("INSERT INTO ponte_nonces (nonce, ts) VALUES (?, ?)", (f"{projeto}:{nonce}", int(agora)))
        except Exception:
            return web.json_response({"erro": "repetido"}, status=409)
        return projeto, dados

    async def heartbeat(request: web.Request) -> web.Response:
        r = await autenticar(request, "heartbeat")
        if isinstance(r, web.Response):
            return r
        projeto, d = r
        await banco.executar(
            "INSERT INTO ponte_projetos (projeto, versao, ping_ms, uptime_s, ultimo_visto) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(projeto) DO UPDATE SET versao = excluded.versao, ping_ms = excluded.ping_ms, uptime_s = excluded.uptime_s, ultimo_visto = excluded.ultimo_visto",
            (projeto, d["versao"], d["ping_ms"], d["uptime_s"], int(relogio())),
        )
        return web.json_response({"ok": True})

    async def evento(request: web.Request) -> web.Response:
        r = await autenticar(request, "evento")
        if isinstance(r, web.Response):
            return r
        projeto, d = r
        await banco.executar("INSERT INTO ponte_eventos (ts, projeto, tipo, codigo, detalhe) VALUES (?, ?, ?, ?, ?)", (int(relogio()), projeto, d["tipo"], d["codigo"], d["detalhe"]))
        await banco.executar("DELETE FROM ponte_eventos WHERE id NOT IN (SELECT id FROM ponte_eventos ORDER BY id DESC LIMIT 500)")
        return web.json_response({"ok": True})

    async def status(request: web.Request) -> web.Response:
        agora = relogio()
        linhas = await banco.todos("SELECT projeto, versao, ultimo_visto FROM ponte_projetos ORDER BY projeto")
        vistos = {r["projeto"]: r for r in linhas}
        saida = []
        for p in sorted(set(segredos) | set(vistos)):
            r = vistos.get(p)
            saida.append({"projeto": p, "estado": estado_de(r["ultimo_visto"] if r else 0, agora), "versao": r["versao"] if r else ""})
        return web.json_response({"projetos": saida})

    return [web.post("/anubis/v1/heartbeat", heartbeat), web.post("/anubis/v1/evento", evento), web.get("/anubis/v1/status", status)]
