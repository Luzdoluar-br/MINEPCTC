"""Ponto de entrada do bot. Tudo o que muda entre projetos fica em projeto.json, blueprint.json, personalidades/ e cogs/."""
import sys
from pathlib import Path

RAIZ_BOT = Path(__file__).resolve().parent
for caminho in (RAIZ_BOT.parent, RAIZ_BOT):  # nucleo/ fica na raiz do repositório; cogs/ fica ao lado deste arquivo
    if str(caminho) not in sys.path:
        sys.path.insert(0, str(caminho))

from nucleo.bot_base import executar  # noqa: E402

if __name__ == "__main__":
    executar(RAIZ_BOT)
