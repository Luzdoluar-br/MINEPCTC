"""Servidor web mínimo: /healthz para o Railway (e as rotas da ponte, no caso da Solaris)."""
from __future__ import annotations

import time

from aiohttp import web


def criar_app(info: dict, *, pronto, rotas: list[web.RouteDef] | None = None) -> web.Application:
    """`info` = {"projeto", "versao"}. `pronto` é uma função sem argumentos que diz se o Discord está conectado."""
    inicio = time.monotonic()

    async def healthz(_: web.Request) -> web.Response:
        return web.json_response({"ok": True, "projeto": info.get("projeto", ""), "versao": info.get("versao", ""), "discord": bool(pronto()), "uptime_s": int(time.monotonic() - inicio)})

    app = web.Application(client_max_size=4096)
    app.add_routes([web.get("/healthz", healthz), web.get("/", healthz)])
    if rotas:
        app.add_routes(rotas)
    return app


async def iniciar(app: web.Application, porta: int) -> web.AppRunner:
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", porta).start()
    return runner
