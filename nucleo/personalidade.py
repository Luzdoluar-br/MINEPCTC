"""Personalidade em arquivos: prompt.md, vocabulario.json e frases.json. Troca sem mexer no código (recarregar_se_mudou)."""
from __future__ import annotations

import json
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

INTENCOES = (
    "saudacao", "despedida", "agradecimento", "elogio", "pergunta", "ajuda", "tristeza",
    "provocacao", "ofensa", "risada", "injecao", "crise", "desconhecida",
)
OBRIGATORIAS = INTENCOES + ("boas_vindas", "adeus", "erro", "sem_permissao", "ia_fora", "sobre")
HUMORES = ("animado", "neutro", "quieto")


class PersonalidadeErro(Exception):
    """Arquivos de personalidade incompletos ou inválidos."""

    def __init__(self, problemas: list[str]):
        super().__init__("; ".join(problemas))
        self.problemas = problemas


@dataclass(frozen=True)
class Personalidade:
    pasta: Path
    nome: str
    prompt: str
    vocabulario: dict
    frases: dict

    @property
    def cor(self) -> int:
        bruto = str(self.vocabulario.get("cor", "#888888")).lstrip("#")
        try:
            return int(bruto, 16)
        except ValueError:
            return 0x888888

    @property
    def limite_resposta(self) -> int:
        return int(self.vocabulario.get("limite_resposta", 600))

    def frases_de(self, categoria: str, humor: str = "neutro") -> list[str]:
        bloco = self.frases.get(categoria)
        if isinstance(bloco, list):
            return bloco
        if isinstance(bloco, dict):
            return bloco.get(humor) or bloco.get("neutro") or next((v for v in bloco.values() if v), [])
        return []

    def escolher(self, categoria: str, humor: str = "neutro", *, evitar: str | None = None, aleatorio: Callable[[], float] = random.random, **vars: str) -> str:
        opcoes = self.frases_de(categoria, humor)
        if not opcoes:
            return ""
        def formatar(modelo: str) -> str:
            for chave, valor in vars.items():
                modelo = modelo.replace("{" + chave + "}", str(valor))
            return modelo

        i = int(aleatorio() * len(opcoes)) % len(opcoes)
        texto = formatar(opcoes[i])
        if len(opcoes) > 1 and evitar is not None and texto == evitar:  # compara já formatado (é assim que a última frase é guardada)
            texto = formatar(opcoes[(i + 1) % len(opcoes)])
        return texto


def validar(frases: dict, vocabulario: dict, prompt: str) -> list[str]:
    problemas: list[str] = []
    if len(prompt.strip()) < 400:
        problemas.append("prompt.md curto demais (mínimo 400 caracteres)")
    if not vocabulario.get("nome_exibicao"):
        problemas.append("vocabulario.json sem nome_exibicao")
    for categoria in OBRIGATORIAS:
        bloco = frases.get(categoria)
        if not bloco:
            problemas.append(f"frases.json sem a categoria '{categoria}'")
            continue
        listas = [bloco] if isinstance(bloco, list) else list(bloco.values()) if isinstance(bloco, dict) else None
        if listas is None or not any(isinstance(l, list) and l for l in listas):
            problemas.append(f"categoria '{categoria}' vazia ou em formato inválido")
            continue
        if isinstance(bloco, dict):
            for humor in bloco:
                if humor not in HUMORES:
                    problemas.append(f"categoria '{categoria}' com humor desconhecido '{humor}'")
        for l in listas:
            for frase in l:
                if not isinstance(frase, str) or not frase.strip():
                    problemas.append(f"categoria '{categoria}' com frase vazia")
                elif "@everyone" in frase or "@here" in frase:
                    problemas.append(f"categoria '{categoria}' tem menção em massa")
    return problemas


def carregar(pasta: str | Path) -> Personalidade:
    pasta = Path(pasta)
    try:
        prompt = (pasta / "prompt.md").read_text(encoding="utf-8")
        vocabulario = json.loads((pasta / "vocabulario.json").read_text(encoding="utf-8"))
        frases = json.loads((pasta / "frases.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise PersonalidadeErro([f"não consegui ler os arquivos de {pasta.name}: {type(e).__name__}"]) from e
    problemas = validar(frases, vocabulario, prompt)
    if problemas:
        raise PersonalidadeErro(problemas)
    return Personalidade(pasta=pasta, nome=str(vocabulario["nome_exibicao"]), prompt=prompt, vocabulario=vocabulario, frases=frases)


class Repositorio:
    """Guarda a personalidade carregada e a troca por uma nova se os arquivos mudarem. Se a nova for inválida, mantém a antiga."""

    def __init__(self, pasta: str | Path):
        self.pasta = Path(pasta)
        self.atual = carregar(self.pasta)
        self._marca = self._assinatura()
        self.ultimo_erro: list[str] = []

    def _assinatura(self) -> tuple:
        return tuple((n, (self.pasta / n).stat().st_mtime_ns) for n in ("prompt.md", "vocabulario.json", "frases.json") if (self.pasta / n).exists())

    def recarregar(self) -> bool:
        """Recarrega agora. True = trocou. Em erro, mantém a anterior e guarda os problemas."""
        try:
            nova = carregar(self.pasta)
        except PersonalidadeErro as e:
            self.ultimo_erro = e.problemas
            return False
        self.atual, self._marca, self.ultimo_erro = nova, self._assinatura(), []
        return True

    def recarregar_se_mudou(self) -> bool:
        return self._assinatura() != self._marca and self.recarregar()
