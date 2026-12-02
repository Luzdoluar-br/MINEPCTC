"""Configuração por variáveis de ambiente. Segredos nunca aparecem em repr, log nem mensagem de erro."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

PROJETOS = ("anubis", "vulpus", "istar", "sonhe", "pctc")
TOKEN_DISCORD = re.compile(r"[MNO][A-Za-z0-9_-]{23,26}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,40}")


class ConfigErro(Exception):
    """Configuração inválida. A mensagem lista NOMES de variáveis, nunca valores."""


@dataclass(frozen=True)
class Config:
    projeto: str
    token: str = field(repr=False)
    guild_id: int = 0
    data_dir: Path = Path("dados")
    dono_ids: frozenset = frozenset()
    log_level: str = "INFO"
    porta: int = 8080
    anubis_url: str = ""
    anubis_segredo: str = field(default="", repr=False)
    ia_provedor: str = ""
    ia_chave: str = field(default="", repr=False)
    ia_modelo: str = "claude-haiku-5-5"
    segredos_projetos: Mapping[str, str] = field(default_factory=dict, repr=False)

    @property
    def ia_ligada(self) -> bool:
        return bool(self.ia_provedor and self.ia_chave)

    @property
    def ponte_ligada(self) -> bool:
        return bool(self.anubis_url and self.anubis_segredo)

    def segredos(self) -> list[str]:
        """Tudo o que é segredo, para o filtro de log."""
        itens = [self.token, self.anubis_segredo, self.ia_chave, *self.segredos_projetos.values()]
        return [s for s in itens if s]


def _inteiro(env: Mapping[str, str], nome: str, padrao: int | None = None) -> int:
    bruto = (env.get(nome) or "").strip()
    if not bruto:
        if padrao is None:
            raise ConfigErro(f"Variável ausente: {nome}")
        return padrao
    if not bruto.lstrip("-").isdigit():
        raise ConfigErro(f"Variável {nome} precisa ser um número inteiro")
    return int(bruto)


def carregar(env: Mapping[str, str] | None = None) -> Config:
    env = os.environ if env is None else env
    faltando = [n for n in ("DISCORD_TOKEN", "GUILD_ID", "PROJETO") if not (env.get(n) or "").strip()]
    if faltando:
        raise ConfigErro("Variáveis ausentes: " + ", ".join(faltando))
    projeto = env["PROJETO"].strip().lower()
    if projeto not in PROJETOS:
        raise ConfigErro(f"PROJETO precisa ser um de: {', '.join(PROJETOS)}")
    donos = set()
    for pedaco in re.split(r"[,\s]+", (env.get("DONO_IDS") or "").strip()):
        if pedaco:
            if not pedaco.isdigit():
                raise ConfigErro("DONO_IDS precisa ter só números separados por vírgula")
            donos.add(int(pedaco))
    segredos = {}
    if projeto == "anubis":
        for p in PROJETOS:
            if p != "anubis" and (env.get(f"SEGREDO_{p.upper()}") or "").strip():
                segredos[p] = env[f"SEGREDO_{p.upper()}"].strip()
    return Config(
        projeto=projeto,
        token=env["DISCORD_TOKEN"].strip(),
        guild_id=_inteiro(env, "GUILD_ID"),
        data_dir=Path((env.get("DATA_DIR") or "dados").strip()),
        dono_ids=frozenset(donos),
        log_level=(env.get("LOG_LEVEL") or "INFO").strip().upper(),
        porta=_inteiro(env, "PORT", 8080),
        anubis_url=(env.get("ANUBIS_URL") or "").strip().rstrip("/"),
        anubis_segredo=(env.get("ANUBIS_SEGREDO") or "").strip(),
        ia_provedor=(env.get("IA_PROVEDOR") or "").strip().lower(),
        ia_chave=(env.get("IA_API_KEY") or "").strip(),
        ia_modelo=(env.get("IA_MODELO") or "claude-haiku-5-5").strip(),
        segredos_projetos=segredos,
    )


def mascarar(texto: str, segredos: list[str]) -> str:
    """Troca por *** qualquer segredo conhecido e qualquer coisa com cara de token do Discord."""
    for s in sorted(segredos, key=len, reverse=True):
        if len(s) >= 6:
            texto = texto.replace(s, "***")
    return TOKEN_DISCORD.sub("***", texto)
