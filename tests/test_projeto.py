"""Cada repositório de projeto precisa subir: projeto.json coerente, personalidade completa, blueprint válido com o canal da rede e cogs extras importáveis.
Este arquivo é copiado para todos os projetos junto com o núcleo e testa o que está em ./bot."""
import hashlib
import importlib
import json
import sys
from pathlib import Path

import pytest

from nucleo import estrutura
from nucleo.config import PROJETOS
from nucleo.personalidade import carregar
from nucleo.rede import NOME_CANAL_REDE, REDE

RAIZ = Path(__file__).resolve().parent.parent
BOT = RAIZ / "bot"
META = json.loads((BOT / "projeto.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module", autouse=True)
def caminho_do_bot():
    sys.path.insert(0, str(BOT))
    yield
    sys.path.remove(str(BOT))


def test_projeto_json_tem_o_necessario():
    assert META["projeto"] in PROJETOS
    assert META["personalidade"] and META["servidor"] and META["versao"]
    assert (BOT / "main.py").exists()


def test_personalidade_do_projeto_carrega_completa_e_so_a_dele():
    pasta = BOT / "personalidades" / META["personalidade"]
    p = carregar(pasta)
    assert p.nome and len(p.prompt) > 1500
    assert [x.name for x in (BOT / "personalidades").iterdir() if x.is_dir()] == [META["personalidade"]], "cada projeto só carrega a sua personalidade"


def test_blueprint_valido_e_com_o_canal_da_rede():
    bp = estrutura.carregar_blueprint(BOT / "blueprint.json")
    canais = [c for cat in bp["categorias"] for c in cat["canais"]]
    rede = [c for c in canais if c["nome"] == NOME_CANAL_REDE]
    assert len(rede) == 1, "todo servidor tem exatamente um canal ♊☏-servidores-☏♊"
    assert rede[0]["funcao"] == "servidores" and "{rede}" in rede[0]["mensagem"]["texto"]
    funcoes = {c.get("funcao") or c["chave"] for c in canais}
    assert {"boas_vindas", "logs", "denuncias", "sugestoes", "anuncios"} <= funcoes, "o núcleo espera estes canais configurados"
    assert any(cat["chave"] == "tiquetes" for cat in bp["categorias"])
    chaves = {c["chave"] for c in bp["cargos"]}
    assert {"dono", "guardiao", "moderador", "membro", "silenciado"} <= chaves
    assert all(k.startswith("eq_") for k in chaves - {"dono", "guardiao", "moderador", "membro", "silenciado"}), "cargo extra só como equipe de comunidade (eq_*)"


def test_nenhum_cargo_do_blueprint_tem_administrador():
    for c in estrutura.carregar_blueprint(BOT / "blueprint.json")["cargos"]:
        assert not estrutura.permissoes_de(c["perms"]).administrator


def test_cogs_extras_importam_e_tem_setup():
    for modulo in META.get("cogs_extras", []):
        m = importlib.import_module(modulo)
        assert callable(getattr(m, "setup", None)), modulo


def test_a_rede_lista_os_cinco_projetos_e_o_prompt_trata_de_memoria_isolada():
    assert {n for n, _, _ in REDE} == {"ANÚBIS", "SONHE", "PCTC", "VULPUS", "ISTAR"}
    prompt = (BOT / "personalidades" / META["personalidade"] / "prompt.md").read_text(encoding="utf-8").lower()
    assert "memória" in prompt and "nunca revele" in prompt and "cvv" in prompt


def _hash(caminho: Path) -> str:
    return hashlib.sha256(caminho.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def test_nucleo_em_dia_com_o_manifesto_quando_vendorizado():
    """Nas cópias (MINEISTAR, MINEPCTC), editar nucleo/ sem passar pelo repositório ANUBIS quebra este teste."""
    if not (RAIZ / "NUCLEO_VENDORIZADO").exists():
        pytest.skip("repositório de origem (ANUBIS): o manifesto só vale nas cópias")
    manifesto = {}
    for linha in (RAIZ / "MANIFESTO.sha256").read_text(encoding="utf-8").splitlines():
        h, _, nome = linha.partition("  ")
        manifesto[nome.strip()] = h.strip()
    alterados = [n for n, h in manifesto.items() if not (RAIZ / n).exists() or _hash(RAIZ / n) != h]
    assert alterados == [], f"núcleo divergiu do ANUBIS: {alterados}"
    atuais = {str(p.relative_to(RAIZ)).replace("\\", "/") for p in (RAIZ / "nucleo").rglob("*.py") if "__pycache__" not in p.parts}
    assert atuais <= set(manifesto), f"arquivo de núcleo fora do manifesto: {sorted(atuais - set(manifesto))}"
