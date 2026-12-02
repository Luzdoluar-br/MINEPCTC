"""Organização de servidor existente: plano validado, nada some, desfazer funciona e a segunda rodada não duplica."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from nucleo import organizacao as org
from nucleo.organizacao import Item, NOVA

# cats: 1=ENTRADA(pos 5) 2=MISC(pos 2) 3=STAFF(pos 3) 4=KOPE(pos 0) ; canais: 10 solto, 11 em MISC (tíquetes), 12 decorativo em MISC, 13 em ENTRADA
ITENS = [Item(1, "ENTRADA", True, None, 5), Item(2, "MISC", True, None, 2), Item(3, "STAFF", True, None, 3), Item(4, "KOPE", True, None, 0),
         Item(10, "contador", False, None, 0), Item(11, "tíquetes", False, 2, 0), Item(12, "━━━", False, 2, 1), Item(13, "regras", False, 1, 0)]
PLANO = {"categorias_em_ordem": [1, 2, 3, 4], "categoria_nova": {"nome": "📦 SOBRAS", "ver_cargos": [900]},
         "mover": [{"canal": 12, "para": "nova", "sincronizar": True, "motivo": "separador decorativo"}]}


def test_ordem_final_poe_a_categoria_nova_no_fim_e_so_move_o_pedido():
    rel = org.calcular(ITENS, PLANO)
    assert rel.ordem == [1, 2, 3, 4, NOVA]
    assert rel.movimentos == [(12, NOVA, True, "separador decorativo")]
    assert "tíquetes" not in rel.texto(ITENS).split("Canais movidos:")[1]


def test_categoria_fora_do_plano_vai_para_o_fim_com_aviso():
    rel = org.calcular(ITENS, {**PLANO, "categorias_em_ordem": [2, 1]})
    assert rel.ordem[:2] == [2, 1] and rel.ordem[-1] == NOVA and set(rel.ordem[2:-1]) == {3, 4}
    assert any("fora do plano" in a for a in rel.avisos)


def test_payload_tem_posicao_das_categorias_depois_dos_canais_soltos_e_novo_pai():
    rel = org.calcular(ITENS, PLANO)
    p = org.montar_payload(ITENS, rel, id_nova=77)
    cats = {x["id"]: x["position"] for x in p if "parent_id" not in x}
    assert cats == {"1": 1, "2": 2, "3": 3, "4": 4, "77": 5}, "1 canal solto no topo: categorias começam na posição 1"
    mov = [x for x in p if "parent_id" in x]
    assert mov == [{"id": "12", "parent_id": "77", "position": 0, "lock_permissions": True}]


def test_varios_movidos_para_a_mesma_categoria_ficam_em_sequencia_depois_dos_irmaos():
    itens = ITENS + [Item(14, "outro", False, 1, 1)]
    plano = {**PLANO, "mover": [{"canal": 12, "para": 1, "motivo": "a"}, {"canal": 11, "para": 1, "motivo": "b"}], "categoria_nova": None}
    plano.pop("categoria_nova")
    rel = org.calcular(itens, plano)
    p = [x for x in org.montar_payload(itens, rel, None) if "parent_id" in x]
    assert [(x["id"], x["position"], x["lock_permissions"]) for x in p] == [("12", 2, False), ("11", 3, False)]


def test_segunda_rodada_reaproveita_a_categoria_existente():
    itens = ITENS + [Item(77, "📦 SOBRAS", True, None, 6)]
    rel = org.calcular(itens, PLANO)
    assert rel.ordem.count(77) == 1 and NOVA not in rel.ordem
    assert rel.movimentos[0][1] == 77
    itens2 = [Item(i.id, i.nome, i.categoria, 77 if i.id == 12 else i.pai_id, i.posicao) for i in itens]
    assert org.calcular(itens2, PLANO).movimentos == [], "canal já no destino: nada a fazer"


@pytest.mark.parametrize("mudanca,trecho", [
    ({"categorias_em_ordem": [1, 1]}, "repete"),
    ({"categoria_nova": {"nome": "X"}}, "ver_cargos"),
    ({"mover": [{"canal": "12", "para": "nova", "motivo": "x"}]}, "id numérico"),
    ({"mover": [{"canal": 12, "para": "nova"}]}, "motivo"),
    ({"mover": [{"canal": 12, "para": "nova", "motivo": "a"}, {"canal": 12, "para": "nova", "motivo": "b"}]}, "duas vezes"),
])
def test_plano_invalido_e_recusado(mudanca, trecho):
    problemas = org.validar_plano({**PLANO, **mudanca})
    assert any(trecho in p for p in problemas), problemas


def test_plano_com_canal_ou_categoria_inexistente_ou_categoria_movida_e_recusado():
    with pytest.raises(ValueError, match="não existe"):
        org.calcular(ITENS, {**PLANO, "categorias_em_ordem": [1, 999]})
    with pytest.raises(ValueError, match="não existe"):
        org.calcular(ITENS, {**PLANO, "mover": [{"canal": 999, "para": "nova", "motivo": "x"}]})
    with pytest.raises(ValueError, match="categoria"):
        org.calcular(ITENS, {**PLANO, "mover": [{"canal": 2, "para": "nova", "motivo": "x"}]})
    with pytest.raises(ValueError, match="não é uma categoria"):
        org.calcular(ITENS, {**PLANO, "mover": [{"canal": 12, "para": 13, "motivo": "x"}]})


# ---------------------------------------------------------------------------------------------------- com um servidor simulado
def _canal(cid, nome, categoria=False, pai=None, pos=0, overwrites=None):
    c = MagicMock(spec=discord.CategoryChannel if categoria else discord.TextChannel)
    c.id, c.name, c.position, c.category_id = cid, nome, pos, pai
    c.overwrites = overwrites or {}
    return c


class GuildFalso:
    def __init__(self):
        self.id, self.name = 5, "Servidor"
        self.default_role = MagicMock(spec=discord.Role)
        self.default_role.id = 5
        self.me = None
        self.role_admin = MagicMock(spec=discord.Role)
        self.role_admin.id = 900
        self.channels = [_canal(1, "ENTRADA", True, pos=1), _canal(2, "MISC", True, pos=2),
                         _canal(11, "tíquetes", False, 2, 0), _canal(12, "━━━", False, 2, 1, {self.default_role: discord.PermissionOverwrite(send_messages=False)})]
        self.http = SimpleNamespace(bulk_channel_update=AsyncMock(), edit_channel=AsyncMock())
        self._state = SimpleNamespace(http=self.http)
        self.criadas = []

    def get_role(self, i):
        return self.role_admin if i == 900 else None

    async def create_category(self, nome, *, overwrites=None, reason=None):
        c = _canal(77, nome, True, pos=3, overwrites=overwrites)
        self.channels.append(c)
        self.criadas.append(c)
        return c


def _enviado(g):
    """Tudo o que foi mandado ao Discord. O endpoint só aceita UMA troca de categoria por chamada: confere isso em cada uma."""
    chamadas = [c.args[1] for c in g.http.bulk_channel_update.await_args_list]
    assert all(sum(1 for x in lote if "parent_id" in x) <= 1 for lote in chamadas), "mais de uma troca de categoria na mesma chamada"
    return [x for lote in chamadas for x in lote]


def test_simular_nao_altera_nada_e_aplicar_grava_backup_antes_de_mexer(tmp_path):
    plano = {"categorias_em_ordem": [2, 1], "categoria_nova": {"nome": "📦 SOBRAS", "ver_cargos": [900]}, "mover": [{"canal": 12, "para": "nova", "sincronizar": True, "motivo": "decorativo"}]}

    async def c():
        g = GuildFalso()
        _, linhas = await org.executar_plano(g, plano, aplicar=False, pasta_backup=tmp_path)
        assert "simulação" in linhas[-1] and not g.criadas and not g.http.bulk_channel_update.await_count and not list(tmp_path.iterdir())
        rel, linhas = await org.executar_plano(g, plano, aplicar=True, pasta_backup=tmp_path, pausa=0)
        assert len(g.criadas) == 1 and g.criadas[0].overwrites[g.default_role].view_channel is False and g.criadas[0].overwrites[g.role_admin].view_channel is True
        backup = json.loads(next(tmp_path.iterdir()).read_text(encoding="utf-8"))
        assert [x["id"] for x in backup["canais"]] == [1, 2, 11, 12] and backup["canais"][3]["pai"] == 2, "backup tirado ANTES da categoria nova"
        payload = _enviado(g)
        assert {"id": "12", "parent_id": "77", "position": 0, "lock_permissions": True} in payload
        assert [x["id"] for x in sorted((x for x in payload if "parent_id" not in x), key=lambda x: x["position"])] == ["2", "1", "77"]
        return backup

    asyncio.run(c())


def test_restaurar_devolve_pai_posicao_e_permissoes(tmp_path):
    plano = {"categorias_em_ordem": [2, 1], "categoria_nova": {"nome": "📦 SOBRAS", "ver_cargos": [900]}, "mover": [{"canal": 12, "para": "nova", "sincronizar": True, "motivo": "x"}]}

    async def c():
        g = GuildFalso()
        antes = org.tirar_retrato(g)
        assert antes["canais"][3]["overwrites"][0]["deny"] == str(discord.Permissions(send_messages=True).value)
        # estado "depois": o canal foi para a categoria nova e perdeu o overwrite
        g.channels[3].category_id, g.channels[3].overwrites = 77, {}
        g.channels.append(_canal(77, "📦 SOBRAS", True, pos=3))
        linhas = await org.restaurar(g, antes, aplicar=False)
        assert "simulação" in linhas[-1] and not g.http.bulk_channel_update.await_count
        await org.restaurar(g, antes, aplicar=True)
        payload = _enviado(g)
        assert {"id": "12", "position": 1, "parent_id": "2", "lock_permissions": False} in payload
        assert all(x["id"] != "77" for x in payload), "categoria nova não é tocada"
        g.http.edit_channel.assert_awaited_once()
        assert g.http.edit_channel.await_args.args[0] == 12 and g.http.edit_channel.await_args.kwargs["permission_overwrites"] == antes["canais"][3]["overwrites"]
        with pytest.raises(ValueError, match="outro servidor"):
            await org.restaurar(g, {**antes, "guild": 1}, aplicar=True)

    asyncio.run(c())


def test_nenhuma_chamada_apaga_ou_renomeia():
    import inspect
    fonte = inspect.getsource(org)
    for proibido in (".delete(", "delete_channel", ".edit(name", "rename"):
        assert proibido not in fonte


def test_varias_trocas_de_categoria_vao_em_chamadas_separadas(tmp_path):
    plano = {"categorias_em_ordem": [1, 2], "categoria_nova": {"nome": "📦 SOBRAS", "ver_cargos": [900]},
             "mover": [{"canal": 11, "para": "nova", "motivo": "a"}, {"canal": 12, "para": "nova", "motivo": "b"}]}

    async def c():
        g = GuildFalso()
        await org.executar_plano(g, plano, aplicar=True, pasta_backup=tmp_path, pausa=0)
        chamadas = [c.args[1] for c in g.http.bulk_channel_update.await_args_list]
        assert len(chamadas) == 3 and [len(x) for x in chamadas] == [3, 1, 1]
        assert [x[0]["id"] for x in chamadas[1:]] == ["11", "12"] and [x[0]["position"] for x in chamadas[1:]] == [0, 1]

    asyncio.run(c())
