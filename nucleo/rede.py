"""Lista das comunidades da rede Anúbis, usada na mensagem do canal ♊☏-servidores-☏♊ de cada servidor.
Texto público e curto: sem convites (a equipe cola os convites quando quiser) e sem nada de dentro das comunidades.
Cada comunidade tem um estado: só as «ativo» têm bot de pé; «em_breve» aparece como aviso; «oculto» ainda não é divulgada."""
from __future__ import annotations

NOME_CANAL_REDE = "♊☏-servidores-☏♊"
ESTADOS = {"ativo": "🟢 no ar", "em_breve": "🕯️ em breve"}

# (comunidade, estado, descrição curta). Ao ligar um projeto, troque o estado aqui; mensagens já postadas a equipe edita na mão ou republica.
REDE: list[tuple[str, str, str]] = [
    ("ANÚBIS", "em_breve", "a Matriz: o farol que mostra se a luz de cada projeto está acesa."),
    ("SONHE", "ativo", "expedição, registros e a atmosfera onírica do Subúrbio."),
    ("PCTC", "em_breve", "o salão elegante e intenso da comunidade brasileira."),
    ("VULPUS", "ativo", "comunidade de Minecraft Bedrock: raposas, clãs e Kitsune."),
    ("ISTAR", "oculto", "a rua à noite: papo solto, sem pressa."),
]


def texto_rede() -> str:
    linhas = [f"**{nome}** · {ESTADOS[estado]} — {desc}" for nome, estado, desc in REDE if estado in ESTADOS]
    return "\n".join(linhas) + "\n\nCada comunidade tem a própria equipe, regras e memória. Para entrar, peça o convite à equipe do servidor."
