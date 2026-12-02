"""Organização de um servidor que JÁ existe: reordena categorias, move canais "sobrando" para uma categoria separada e guarda um backup para desfazer.

Regras de segurança: nunca apaga nada, nunca renomeia, nunca mexe em cargo, e só muda a permissão de um canal quando o plano pede (`sincronizar`);
nesse caso o backup guarda as permissões originais e `restaurar` devolve tudo. `calcular` é puro (testável sem Discord); `executar_plano` simula por padrão.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import discord

log = logging.getLogger("anubis.organizacao")

NOVA = "nova"  # nome interno da categoria criada pelo plano


@dataclass
class Item:
    id: int
    nome: str
    categoria: bool
    pai_id: int | None
    posicao: int


@dataclass
class Resultado:
    ordem: list[int | str] = field(default_factory=list)  # ids das categorias na ordem final (NOVA = a categoria nova)
    movimentos: list[tuple[int, int | str, bool, str]] = field(default_factory=list)  # (canal, destino, sincronizar, motivo)
    avisos: list[str] = field(default_factory=list)

    def texto(self, itens: list[Item]) -> str:
        nome = {i.id: i.nome for i in itens}
        linhas = ["Ordem das categorias:"] + [f"  {n + 1}. {nome.get(c, '📦 (categoria nova)') if c != NOVA else '📦 (categoria nova)'}" for n, c in enumerate(self.ordem)]
        if self.movimentos:
            linhas.append("Canais movidos:")
            for cid, dest, sinc, motivo in self.movimentos:
                destino = "📦 (categoria nova)" if dest == NOVA else nome.get(dest, str(dest))
                linhas.append(f"  «{nome.get(cid, cid)}» → {destino}{' (permissão sincronizada)' if sinc else ''} — {motivo}")
        linhas += [f"Aviso: {a}" for a in self.avisos]
        return "\n".join(linhas)


# ---------------------------------------------------------------------------------------------------- plano puro
def validar_plano(plano: dict) -> list[str]:
    p: list[str] = []
    ordem = plano.get("categorias_em_ordem", [])
    if not isinstance(ordem, list) or not all(isinstance(x, int) and not isinstance(x, bool) for x in ordem):
        p.append("categorias_em_ordem precisa ser uma lista de ids (números)")
    elif len(set(ordem)) != len(ordem):
        p.append("categorias_em_ordem repete uma categoria")
    nova = plano.get("categoria_nova")
    if nova is not None:
        if not nova.get("nome") or len(nova["nome"]) > 100:
            p.append("categoria_nova: nome vazio ou longo")
        if not isinstance(nova.get("ver_cargos", []), list) or not all(isinstance(x, int) for x in nova.get("ver_cargos", [])):
            p.append("categoria_nova: ver_cargos precisa ser lista de ids de cargo")
        if nova.get("privada", True) and not nova.get("ver_cargos"):
            p.append("categoria_nova privada precisa de ver_cargos (senão ninguém da equipe a enxerga)")
        if NOVA not in ordem and plano.get("posicao_nova", "fim") not in ("fim", "inicio"):
            p.append("posicao_nova precisa ser 'fim' ou 'inicio'")
    vistos: set[int] = set()
    for m in plano.get("mover", []):
        cid = m.get("canal")
        if not isinstance(cid, int) or isinstance(cid, bool):
            p.append(f"mover: canal precisa ser um id numérico ({cid!r})")
            continue
        if cid in vistos:
            p.append(f"mover: canal {cid} aparece duas vezes")
        vistos.add(cid)
        if m.get("para") != NOVA and not isinstance(m.get("para"), int):
            p.append(f"mover {cid}: 'para' precisa ser '{NOVA}' ou o id de uma categoria")
        if m.get("para") == NOVA and nova is None:
            p.append(f"mover {cid}: pede a categoria nova, mas o plano não define categoria_nova")
        if not m.get("motivo"):
            p.append(f"mover {cid}: informe o motivo (vai para o relatório)")
    return p


def calcular(itens: list[Item], plano: dict) -> Resultado:
    problemas = validar_plano(plano)
    if problemas:
        raise ValueError("plano inválido: " + "; ".join(problemas))
    por_id = {i.id: i for i in itens}
    categorias = sorted((i for i in itens if i.categoria), key=lambda i: (i.posicao, i.id))
    rel = Resultado()
    ordem: list[int | str] = []
    for cid in plano.get("categorias_em_ordem", []):
        if cid not in por_id or not por_id[cid].categoria:
            raise ValueError(f"categoria {cid} não existe no servidor")
        ordem.append(cid)
    nova = plano.get("categoria_nova")
    ja_existe = next((c.id for c in categorias if nova is not None and c.nome == nova["nome"]), None)  # segunda rodada: reaproveita, não duplica
    alvo_nova: int | str = ja_existe if ja_existe is not None else NOVA
    restantes = [c.id for c in categorias if c.id not in ordem and c.id != ja_existe]
    if restantes:
        rel.avisos.append("categorias fora do plano ficam no fim, na ordem de hoje: " + ", ".join(por_id[c].nome for c in restantes))
    ordem += restantes
    if nova is not None and ja_existe not in ordem:
        if plano.get("posicao_nova", "fim") == "inicio":
            ordem.insert(0, alvo_nova)
        else:
            ordem.append(alvo_nova)
    rel.ordem = ordem
    for m in plano.get("mover", []):
        cid = m["canal"]
        if cid not in por_id:
            raise ValueError(f"canal {cid} não existe no servidor")
        if por_id[cid].categoria:
            raise ValueError(f"«{por_id[cid].nome}» é categoria: o plano move só canais")
        destino = alvo_nova if m["para"] == NOVA else m["para"]
        if destino != NOVA and (destino not in por_id or not por_id[destino].categoria):
            raise ValueError(f"destino {destino} não é uma categoria deste servidor")
        if por_id[cid].pai_id == destino:
            rel.avisos.append(f"«{por_id[cid].nome}» já está na categoria de destino")
            continue
        rel.movimentos.append((cid, destino, bool(m.get("sincronizar", False)), m["motivo"]))
    return rel


def montar_payload(itens: list[Item], rel: Resultado, id_nova: int | None) -> list[dict]:
    """Corpo do PATCH /guilds/{id}/channels: posição das categorias e novo pai dos canais movidos."""
    sem_pai = sum(1 for i in itens if not i.categoria and i.pai_id is None)  # canais soltos ficam no topo; as categorias vêm depois deles
    saida: list[dict] = []
    for n, c in enumerate(rel.ordem):
        cid = id_nova if c == NOVA else c
        if cid is not None:
            saida.append({"id": str(cid), "position": sem_pai + n})
    movidos = {cid for cid, *_ in rel.movimentos}
    proxima: dict[int, int] = {}  # próxima posição livre em cada categoria de destino (depois dos irmãos que ficam)
    for cid, dest, sinc, _ in rel.movimentos:
        destino = id_nova if dest == NOVA else dest
        if destino is None:
            continue
        if destino not in proxima:
            proxima[destino] = sum(1 for i in itens if not i.categoria and i.pai_id == destino and i.id not in movidos)
        saida.append({"id": str(cid), "parent_id": str(destino), "position": proxima[destino], "lock_permissions": sinc})
        proxima[destino] += 1
    return saida


# ---------------------------------------------------------------------------------------------------- Discord
def _http(guild: discord.Guild) -> Any:
    """Cliente HTTP do discord.py (o endpoint de posição em lote não tem método público no Guild)."""
    return guild._state.http


def itens_do_servidor(guild: discord.Guild) -> list[Item]:
    return [Item(c.id, c.name, isinstance(c, discord.CategoryChannel), getattr(c, "category_id", None), c.position) for c in guild.channels]


def _overwrites_brutas(canal: Any) -> list[dict]:
    saida = []
    for alvo, ow in canal.overwrites.items():
        permitido, negado = ow.pair()
        saida.append({"id": str(alvo.id), "type": 0 if isinstance(alvo, discord.Role) else 1, "allow": str(permitido.value), "deny": str(negado.value)})
    return saida


def tirar_retrato(guild: discord.Guild) -> dict:
    """Estado de antes (pai, posição e permissões de cada canal): é o que `restaurar` usa para desfazer."""
    return {"guild": guild.id, "nome": guild.name, "quando": time.strftime("%Y-%m-%d %H:%M:%S"),
            "canais": [{"id": c.id, "nome": c.name, "categoria": isinstance(c, discord.CategoryChannel), "pai": getattr(c, "category_id", None),
                        "posicao": c.position, "overwrites": _overwrites_brutas(c)} for c in guild.channels]}


def _sobreposicoes_da_categoria_nova(guild: discord.Guild, nova: dict) -> dict:
    ow: dict[Any, discord.PermissionOverwrite] = {}
    if nova.get("privada", True):
        ow[guild.default_role] = discord.PermissionOverwrite(view_channel=False)
        for rid in nova.get("ver_cargos", []):
            role = guild.get_role(rid)
            if role is not None:
                ow[role] = discord.PermissionOverwrite(view_channel=True, read_message_history=True)
        if guild.me is not None:
            ow[guild.me] = discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True, read_message_history=True)
    return ow


async def executar_plano(guild: discord.Guild, plano: dict, *, aplicar: bool, pasta_backup: Path | None = None, pausa: float = 0.5) -> tuple[Resultado, list[str]]:
    """Devolve (resultado, linhas de relatório). Sem `aplicar` só descreve; com `aplicar` grava o backup ANTES de mexer."""
    itens = itens_do_servidor(guild)
    rel = calcular(itens, plano)
    linhas = [rel.texto(itens)]
    if not aplicar:
        linhas.append("(simulação: nada foi alterado)")
        return rel, linhas
    razao = "Organização do servidor (plano revisado pelo dono)"
    pasta = Path(pasta_backup or ".")
    pasta.mkdir(parents=True, exist_ok=True)
    arquivo = pasta / f"backup-organizacao-{guild.id}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    arquivo.write_text(json.dumps(tirar_retrato(guild), ensure_ascii=False, indent=1), encoding="utf-8")
    linhas.append(f"Backup salvo: {arquivo}")
    id_nova: int | None = None
    nova = plano.get("categoria_nova")
    if nova is not None and NOVA in rel.ordem:  # só cria se ainda não existe (a segunda rodada reaproveita)
        criada = await guild.create_category(nova["nome"], overwrites=_sobreposicoes_da_categoria_nova(guild, nova), reason=razao)
        id_nova = criada.id
        linhas.append(f"Categoria «{nova['nome']}» criada.")
        await asyncio.sleep(pausa)
        itens = itens_do_servidor(guild)  # a categoria recém-criada já está no cache do servidor
    payload = montar_payload(itens, rel, id_nova)
    await _enviar(guild, payload, razao, pausa)
    linhas.append(f"{len(payload)} ajustes de posição/categoria enviados.")
    return rel, linhas


async def _enviar(guild: discord.Guild, payload: list[dict], razao: str, pausa: float) -> None:
    """O Discord só aceita UMA troca de categoria (parent_id) por chamada: posições vão em lote, cada troca de pai vai sozinha."""
    http = _http(guild)
    posicoes = [x for x in payload if "parent_id" not in x]
    if posicoes:
        await http.bulk_channel_update(guild.id, posicoes, reason=razao)
    for troca in (x for x in payload if "parent_id" in x):
        await asyncio.sleep(pausa)
        await http.bulk_channel_update(guild.id, [troca], reason=razao)


async def restaurar(guild: discord.Guild, retrato: dict, *, aplicar: bool) -> list[str]:
    """Devolve cada canal ao pai e à posição do backup, e as permissões dos canais cujas permissões o plano sincronizou. Não apaga a categoria nova."""
    if retrato.get("guild") != guild.id:
        raise ValueError("este backup é de outro servidor")
    atuais = {c.id: c for c in guild.channels}
    payload: list[dict] = []
    refazer: list[dict] = []
    for c in retrato["canais"]:
        if c["id"] not in atuais:
            continue
        item: dict[str, Any] = {"id": str(c["id"]), "position": c["posicao"]}
        if not c["categoria"]:
            if getattr(atuais[c["id"]], "category_id", None) != c["pai"]:
                item["parent_id"] = str(c["pai"]) if c["pai"] else None
                item["lock_permissions"] = False
            if _overwrites_brutas(atuais[c["id"]]) != c["overwrites"]:
                refazer.append(c)
        payload.append(item)
    linhas = [f"{len(payload)} canais voltam ao lugar do backup; {len(refazer)} têm as permissões devolvidas."]
    if not aplicar:
        return linhas + ["(simulação: nada foi alterado)"]
    await _enviar(guild, payload, "Desfazer a organização (backup)", 0.4)
    for c in refazer:
        await _http(guild).edit_channel(c["id"], permission_overwrites=c["overwrites"], reason="Desfazer a organização (backup)")
        await asyncio.sleep(0.4)
    return linhas + ["Pronto: tudo voltou ao estado do backup (a categoria criada fica vazia; apague-a se quiser)."]
