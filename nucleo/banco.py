"""Banco SQLite próprio de cada bot (nada é compartilhado entre projetos). Migrações numeradas via PRAGMA user_version."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import aiosqlite

MIGRACOES: list[str] = [
    # 1: base
    """
    CREATE TABLE config (chave TEXT PRIMARY KEY, valor TEXT NOT NULL);
    CREATE TABLE auditoria (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, acao TEXT NOT NULL,
        ator_id TEXT NOT NULL, alvo_id TEXT NOT NULL DEFAULT '', resultado TEXT NOT NULL CHECK (resultado IN ('ok','falha','negado')),
        detalhe TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX idx_auditoria_acao ON auditoria (acao, ts);
    CREATE TABLE casos (
        numero INTEGER PRIMARY KEY AUTOINCREMENT, tipo TEXT NOT NULL, alvo_id TEXT NOT NULL, autor_id TEXT NOT NULL,
        motivo TEXT NOT NULL DEFAULT '', criado_em INTEGER NOT NULL, ate INTEGER
    );
    CREATE INDEX idx_casos_alvo ON casos (alvo_id);
    CREATE TABLE memoria (
        id INTEGER PRIMARY KEY AUTOINCREMENT, canal_id TEXT NOT NULL, usuario_id TEXT NOT NULL,
        papel TEXT NOT NULL CHECK (papel IN ('u','b')), texto TEXT NOT NULL, ts INTEGER NOT NULL
    );
    CREATE INDEX idx_memoria ON memoria (canal_id, usuario_id, id);
    CREATE TABLE afinidade (usuario_id TEXT PRIMARY KEY, valor INTEGER NOT NULL DEFAULT 0, atualizado_em INTEGER NOT NULL);
    CREATE TABLE tiquetes (
        id INTEGER PRIMARY KEY AUTOINCREMENT, canal_id TEXT NOT NULL, usuario_id TEXT NOT NULL, assunto TEXT NOT NULL,
        estado TEXT NOT NULL DEFAULT 'aberto' CHECK (estado IN ('aberto','fechado')), criado_em INTEGER NOT NULL, fechado_em INTEGER
    );
    CREATE TABLE sugestoes (
        id INTEGER PRIMARY KEY AUTOINCREMENT, usuario_id TEXT NOT NULL, texto TEXT NOT NULL, mensagem_id TEXT NOT NULL DEFAULT '',
        estado TEXT NOT NULL DEFAULT 'aberta' CHECK (estado IN ('aberta','aprovada','recusada','feita')), criado_em INTEGER NOT NULL
    );
    CREATE TABLE denuncias (
        id INTEGER PRIMARY KEY AUTOINCREMENT, autor_id TEXT NOT NULL, alvo_id TEXT NOT NULL, motivo TEXT NOT NULL,
        mensagem_id TEXT NOT NULL DEFAULT '', estado TEXT NOT NULL DEFAULT 'nova' CHECK (estado IN ('nova','assumida','arquivada')),
        responsavel_id TEXT NOT NULL DEFAULT '', criado_em INTEGER NOT NULL
    );
    CREATE TABLE lembretes (
        id INTEGER PRIMARY KEY AUTOINCREMENT, usuario_id TEXT NOT NULL, canal_id TEXT NOT NULL, texto TEXT NOT NULL,
        quando INTEGER NOT NULL, enviado INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX idx_lembretes ON lembretes (enviado, quando);
    """,
    # 2: ponte (usada pela Solaris; nos outros bots fica vazia)
    """
    CREATE TABLE ponte_projetos (
        projeto TEXT PRIMARY KEY, versao TEXT NOT NULL DEFAULT '', ping_ms INTEGER NOT NULL DEFAULT 0,
        uptime_s INTEGER NOT NULL DEFAULT 0, ultimo_visto INTEGER NOT NULL DEFAULT 0, estado_avisado TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE ponte_eventos (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, projeto TEXT NOT NULL, tipo TEXT NOT NULL,
        codigo TEXT NOT NULL DEFAULT '', detalhe TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE ponte_nonces (nonce TEXT PRIMARY KEY, ts INTEGER NOT NULL);
    """,
]


def agora() -> int:
    return int(time.time())


class Banco:
    def __init__(self, caminho: str | Path):
        self.caminho = str(caminho)
        self._con: aiosqlite.Connection | None = None

    async def conectar(self) -> None:
        if self.caminho != ":memory:":
            Path(self.caminho).parent.mkdir(parents=True, exist_ok=True)
        self._con = await aiosqlite.connect(self.caminho)
        self._con.row_factory = aiosqlite.Row
        await self._con.execute("PRAGMA foreign_keys = ON")
        await self._con.execute("PRAGMA journal_mode = WAL")
        await self.migrar()

    async def fechar(self) -> None:
        if self._con is not None:
            await self._con.close()
            self._con = None

    @property
    def con(self) -> aiosqlite.Connection:
        if self._con is None:
            raise RuntimeError("Banco não conectado")
        return self._con

    async def migrar(self) -> int:
        cur = await self.con.execute("PRAGMA user_version")
        versao = (await cur.fetchone())[0]
        for numero, script in enumerate(MIGRACOES, start=1):
            if numero > versao:
                await self.con.executescript(script)
                await self.con.execute(f"PRAGMA user_version = {numero}")
                await self.con.commit()
        return len(MIGRACOES)

    # ------------------------------------------------------------------ básicos
    async def executar(self, sql: str, params: tuple = ()) -> int:
        cur = await self.con.execute(sql, params)
        await self.con.commit()
        return cur.lastrowid or 0

    async def um(self, sql: str, params: tuple = ()) -> aiosqlite.Row | None:
        cur = await self.con.execute(sql, params)
        return await cur.fetchone()

    async def todos(self, sql: str, params: tuple = ()) -> list[aiosqlite.Row]:
        cur = await self.con.execute(sql, params)
        return list(await cur.fetchall())

    # ------------------------------------------------------------------ configuração
    async def get_config(self, chave: str, padrao: str = "") -> str:
        r = await self.um("SELECT valor FROM config WHERE chave = ?", (chave,))
        return r["valor"] if r else padrao

    async def get_config_int(self, chave: str) -> int:
        v = await self.get_config(chave)
        return int(v) if v.isdigit() else 0

    async def set_config(self, chave: str, valor: Any) -> None:
        await self.executar("INSERT INTO config (chave, valor) VALUES (?, ?) ON CONFLICT(chave) DO UPDATE SET valor = excluded.valor", (chave, str(valor)))

    # ------------------------------------------------------------------ auditoria e casos (nunca levantam erro)
    async def auditar(self, acao: str, ator_id: int | str, alvo_id: int | str = "", resultado: str = "ok", detalhe: str = "") -> None:
        try:
            await self.executar(
                "INSERT INTO auditoria (ts, acao, ator_id, alvo_id, resultado, detalhe) VALUES (?, ?, ?, ?, ?, ?)",
                (agora(), acao, str(ator_id), str(alvo_id), resultado if resultado in ("ok", "falha", "negado") else "falha", detalhe[:500]),
            )
        except Exception:  # auditoria falhar nunca derruba a ação
            import logging

            logging.getLogger("anubis.banco").exception("Falha ao gravar auditoria (%s)", acao)

    async def auditoria_recente(self, limite: int = 20) -> list[aiosqlite.Row]:
        return await self.todos("SELECT * FROM auditoria ORDER BY id DESC LIMIT ?", (max(1, min(limite, 100)),))

    async def caso_criar(self, tipo: str, alvo_id: int, autor_id: int, motivo: str, ate: int | None = None) -> int:
        return await self.executar(
            "INSERT INTO casos (tipo, alvo_id, autor_id, motivo, criado_em, ate) VALUES (?, ?, ?, ?, ?, ?)",
            (tipo, str(alvo_id), str(autor_id), motivo[:500], agora(), ate),
        )

    async def casos_de(self, alvo_id: int, limite: int = 10) -> list[aiosqlite.Row]:
        return await self.todos("SELECT * FROM casos WHERE alvo_id = ? ORDER BY numero DESC LIMIT ?", (str(alvo_id), limite))

    # ------------------------------------------------------------------ memória e afinidade (por usuário e canal, só deste bot)
    async def memoria_gravar(self, canal_id: int, usuario_id: int, papel: str, texto: str, maximo: int = 24) -> None:
        await self.executar("INSERT INTO memoria (canal_id, usuario_id, papel, texto, ts) VALUES (?, ?, ?, ?, ?)", (str(canal_id), str(usuario_id), papel, texto[:1200], agora()))
        await self.executar(
            "DELETE FROM memoria WHERE canal_id = ? AND usuario_id = ? AND id NOT IN (SELECT id FROM memoria WHERE canal_id = ? AND usuario_id = ? ORDER BY id DESC LIMIT ?)",
            (str(canal_id), str(usuario_id), str(canal_id), str(usuario_id), maximo),
        )

    async def memoria_recente(self, canal_id: int, usuario_id: int, limite: int = 8) -> list[tuple[str, str]]:
        linhas = await self.todos("SELECT papel, texto FROM memoria WHERE canal_id = ? AND usuario_id = ? ORDER BY id DESC LIMIT ?", (str(canal_id), str(usuario_id), limite))
        return [(r["papel"], r["texto"]) for r in reversed(linhas)]

    async def memoria_apagar_de(self, usuario_id: int) -> int:
        n1 = (await self.con.execute("DELETE FROM memoria WHERE usuario_id = ?", (str(usuario_id),))).rowcount
        n2 = (await self.con.execute("DELETE FROM afinidade WHERE usuario_id = ?", (str(usuario_id),))).rowcount
        await self.con.commit()
        return (n1 or 0) + (n2 or 0)

    async def memoria_limpar_antiga(self, dias: int = 14) -> int:
        cur = await self.con.execute("DELETE FROM memoria WHERE ts < ?", (agora() - dias * 86400,))
        await self.con.commit()
        return cur.rowcount or 0

    async def afinidade_de(self, usuario_id: int) -> int:
        r = await self.um("SELECT valor FROM afinidade WHERE usuario_id = ?", (str(usuario_id),))
        return int(r["valor"]) if r else 0

    async def afinidade_somar(self, usuario_id: int, delta: int, minimo: int = -10, maximo: int = 20) -> int:
        novo = max(minimo, min(maximo, await self.afinidade_de(usuario_id) + delta))
        await self.executar(
            "INSERT INTO afinidade (usuario_id, valor, atualizado_em) VALUES (?, ?, ?) ON CONFLICT(usuario_id) DO UPDATE SET valor = excluded.valor, atualizado_em = excluded.atualizado_em",
            (str(usuario_id), novo, agora()),
        )
        return novo
