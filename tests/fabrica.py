"""Ajudantes de teste: personalidade completa de mentira e Discord simulado."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

from nucleo.banco import Banco
from nucleo.personalidade import HUMORES, OBRIGATORIAS


def escrever_personalidade(pasta: Path, nome: str = "Teste", **vocab) -> Path:
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / "prompt.md").write_text("Você é a Teste. " + "Fale curto e com carinho. " * 30, encoding="utf-8")
    vocabulario = {"nome_exibicao": nome, "cor": "#aabbcc", "humor_base": "neutro", "limite_resposta": 300, **vocab}
    (pasta / "vocabulario.json").write_text(json.dumps(vocabulario), encoding="utf-8")
    frases = {}
    for cat in OBRIGATORIAS:
        frases[cat] = {h: [f"{cat}-{h}-1 {{nome}}", f"{cat}-{h}-2 {{nome}}"] for h in HUMORES}
    frases["sobre"] = ["Sou um bot de teste em {servidor}."]
    (pasta / "frases.json").write_text(json.dumps(frases), encoding="utf-8")
    return pasta


def com_banco(corpo):
    """Roda `corpo(banco)` com um banco SQLite de verdade em pasta temporária."""

    async def c():
        with tempfile.TemporaryDirectory() as d:
            b = Banco(os.path.join(d, "t.db"))
            await b.conectar()
            try:
                await corpo(b)
            finally:
                await b.fechar()

    asyncio.run(c())


class MembroBotFalso:
    """O próprio bot no servidor (hashável, porque vira chave de overwrite)."""

    id = 999
    top_role = SimpleNamespace(position=50)


class GuildFalso:
    """Servidor simulado que guarda o que o bot cria, para provar idempotência e 'nunca apaga'."""

    def __init__(self, canais=(), cargos=()):
        self.id = 1
        self._n = 1000
        self.default_role = self._role("@everyone", default=True)
        self.roles = [self.default_role]
        self.channels = []
        self.apagou = False
        for nome, tipo, pai in canais:
            self._novo_canal(nome, tipo, pai)
        for nome in cargos:
            self.roles.append(self._role(nome))
        self.me = MembroBotFalso()
        self.edit_role_positions = AsyncMock()
        self.delete_calls = 0

    def _id(self):
        self._n += 1
        return self._n

    def _role(self, nome, default=False):
        r = MagicMock(spec=discord.Role)
        r.id, r.name, r.position, r.managed = self._id(), nome, 1, False
        r.is_default = lambda: default
        return r

    def _novo_canal(self, nome, tipo, pai=None):
        spec = {"categoria": discord.CategoryChannel, "texto": discord.TextChannel, "voz": discord.VoiceChannel, "forum": discord.ForumChannel}[tipo]
        c = MagicMock(spec=spec)
        c.id, c.name = self._id(), nome
        c.category_id = pai
        async def _edit(**kw):
            c.name = kw.get("name", c.name)

        c.edit = AsyncMock(side_effect=_edit)
        c.move = AsyncMock()
        c.send = AsyncMock(return_value=SimpleNamespace(id=self._id()))
        self.channels.append(c)
        return c

    def get_role(self, i):
        return next((r for r in self.roles if r.id == i), None)

    def get_channel(self, i):
        return next((c for c in self.channels if c.id == i), None)

    async def create_role(self, *, name, **kw):
        r = self._role(name)
        self.roles.append(r)
        return r

    async def create_category(self, nome, **kw):
        return self._novo_canal(nome, "categoria")

    async def create_text_channel(self, nome, *, category=None, **kw):
        return self._novo_canal(nome, "texto", category.id if category else None)

    async def create_voice_channel(self, nome, *, category=None, **kw):
        return self._novo_canal(nome, "voz", category.id if category else None)

    async def create_forum(self, nome, *, category=None, **kw):
        return self._novo_canal(nome, "forum", category.id if category else None)
