"""Estrutura do servidor a partir de um blueprint JSON: reaproveita o que existe, cria o que falta e NUNCA apaga nem mexe em canal já existente.
`planejar` é puro (testável sem Discord); `aplicar` executa com `simular=True` por padrão para conferir antes."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import discord

log = logging.getLogger("anubis.estrutura")

VISIBILIDADES = ("publica", "leitura", "equipe", "membros")
TIPOS_CANAL = ("texto", "voz", "anuncio", "forum")
PRESETS = {  # nenhum preset tem Administrador: só o dono do servidor
    "dono": dict(manage_channels=True, manage_roles=True, manage_messages=True, kick_members=True, ban_members=True, moderate_members=True,
                 manage_nicknames=True, view_audit_log=True, mention_everyone=True, manage_threads=True),
    "guardiao": dict(kick_members=True, ban_members=True, manage_messages=True, moderate_members=True, view_audit_log=True, manage_nicknames=True, manage_threads=True),
    "moderador": dict(moderate_members=True, manage_messages=True, manage_threads=True),
    "membro": dict(),
    "silenciado": dict(),
    "tag": dict(),
}
PERMISSOES_PROIBIDAS = {"administrator"}


def normalizar_nome(nome: str) -> str:
    t = unicodedata.normalize("NFKD", nome)  # antes do casefold: letras "decorativas" (𝗗 𝗘 𝗦 𝗣) só viram ASCII depois do NFKD
    t = "".join(c for c in t if not unicodedata.combining(c)).casefold()
    return re.sub(r"[^a-z0-9]+", "", t)


# ---------------------------------------------------------------------------------------------------- validação
def validar_blueprint(bp: dict) -> list[str]:
    p: list[str] = []
    chaves: set[str] = set()

    def unica(chave: str, onde: str) -> None:
        if not chave or not re.fullmatch(r"[a-z0-9_]{2,30}", chave):
            p.append(f"{onde}: chave inválida '{chave}'")
        elif chave in chaves:
            p.append(f"{onde}: chave repetida '{chave}'")
        chaves.add(chave)

    cargos = bp.get("cargos", [])
    chaves_cargo = {c.get("chave") for c in cargos}
    for c in cargos:
        unica("cargo_" + str(c.get("chave")), "cargo")
        if c.get("perms", "tag") not in PRESETS:
            p.append(f"cargo {c.get('chave')}: preset '{c.get('perms')}' não existe")
        if "id" in c and (not isinstance(c["id"], int) or isinstance(c["id"], bool) or c["id"] <= 0):
            p.append(f"cargo {c.get('chave')}: id precisa ser um número inteiro positivo")
        if not c.get("nome") or len(c["nome"]) > 100:
            p.append(f"cargo {c.get('chave')}: nome vazio ou longo")
    for cat in bp.get("categorias", []):
        unica("cat_" + str(cat.get("chave")), "categoria")
        if cat.get("visibilidade", "publica") not in VISIBILIDADES:
            p.append(f"categoria {cat.get('chave')}: visibilidade inválida")
        if not cat.get("nome") or len(cat["nome"]) > 100:
            p.append(f"categoria {cat.get('chave')}: nome vazio ou longo")
        if "depois_de" in cat and not isinstance(cat["depois_de"], str):
            p.append(f"categoria {cat.get('chave')}: depois_de precisa ser um nome de categoria")
        for k in cat.get("cargos_extra", []):
            if k not in chaves_cargo:
                p.append(f"categoria {cat.get('chave')}: cargos_extra cita cargo inexistente '{k}'")
        for ch in cat.get("canais", []):
            unica("canal_" + str(ch.get("chave")), "canal")
            for k in ch.get("cargos_extra", []):
                if k not in chaves_cargo:
                    p.append(f"canal {ch.get('chave')}: cargos_extra cita cargo inexistente '{k}'")
            if ch.get("tipo", "texto") not in TIPOS_CANAL:
                p.append(f"canal {ch.get('chave')}: tipo inválido")
            if ch.get("visibilidade", cat.get("visibilidade", "publica")) not in VISIBILIDADES:
                p.append(f"canal {ch.get('chave')}: visibilidade inválida")
            if not ch.get("nome") or len(ch["nome"]) > 100:
                p.append(f"canal {ch.get('chave')}: nome vazio ou longo")
            if "depois_de" in ch and not isinstance(ch["depois_de"], str):
                p.append(f"canal {ch.get('chave')}: depois_de precisa ser um nome de canal")
            if len(ch.get("topico", "")) > 1000:
                p.append(f"canal {ch.get('chave')}: tópico longo demais")
            m = ch.get("mensagem")
            if m and (len(m.get("texto", "")) > 4000 or len(m.get("titulo", "")) > 250):
                p.append(f"canal {ch.get('chave')}: mensagem inicial longa demais")
            if ch.get("visibilidade", cat.get("visibilidade")) in ("equipe",) and not ({"dono", "guardiao", "moderador"} & chaves_cargo):
                p.append(f"canal {ch.get('chave')}: é da equipe mas não há cargo de equipe no blueprint")
    return p


def carregar_blueprint(caminho: str | Path) -> dict:
    bp = json.loads(Path(caminho).read_text(encoding="utf-8"))
    problemas = validar_blueprint(bp)
    if problemas:
        raise ValueError("blueprint inválido: " + "; ".join(problemas))
    return bp


# ---------------------------------------------------------------------------------------------------- planejamento puro
@dataclass
class CanalAtual:
    id: int
    nome: str
    tipo: str  # texto | voz | categoria | outro
    pai_id: int | None = None


@dataclass
class CargoAtual:
    id: int
    nome: str
    gerenciado: bool = False


@dataclass
class Instantaneo:
    cargos: list[CargoAtual] = field(default_factory=list)
    canais: list[CanalAtual] = field(default_factory=list)


@dataclass
class Acao:
    tipo: str  # cargo | categoria | canal
    chave: str
    nome: str
    estado: str  # criar | reaproveitar | adotar
    alvo_id: int | None = None


def planejar(inst: Instantaneo, bp: dict) -> list[Acao]:
    acoes: list[Acao] = []
    usados: set[int] = set()
    for c in bp.get("cargos", []):
        if c.get("id"):  # servidor já montado com cargos de nome ambíguo (ex.: separadores): liga pelo id, sem adivinhar pelo nome
            alvo = next((r for r in inst.cargos if r.id == c["id"] and r.id not in usados), None)
        else:
            alvo = next((r for r in inst.cargos if not r.gerenciado and r.id not in usados and normalizar_nome(r.nome) == normalizar_nome(c["nome"])), None)
        if alvo:
            usados.add(alvo.id)
        acoes.append(Acao("cargo", c["chave"], c["nome"], "reaproveitar" if alvo else "criar", alvo.id if alvo else None))
    cat_ids: dict[str, int | None] = {}
    for cat in bp.get("categorias", []):
        desejado = normalizar_nome(cat["nome"])
        adotaveis = {normalizar_nome(n) for n in cat.get("adotar", [])}
        alvo = next((c for c in inst.canais if c.tipo == "categoria" and c.id not in usados and normalizar_nome(c.nome) == desejado), None)
        estado = "reaproveitar"
        if alvo is None:
            alvo = next((c for c in inst.canais if c.tipo == "categoria" and c.id not in usados and normalizar_nome(c.nome) in adotaveis), None)
            estado = "adotar"
        if alvo:
            usados.add(alvo.id)
        acoes.append(Acao("categoria", cat["chave"], cat["nome"], estado if alvo else "criar", alvo.id if alvo else None))
        cat_ids[cat["chave"]] = alvo.id if alvo else None
        for ch in cat.get("canais", []):
            tipos = {"voz": ("voz",), "forum": ("forum", "texto")}.get(ch.get("tipo"), ("texto",))  # fórum que virou texto (servidor sem Comunidade) também conta
            nomes = {normalizar_nome(ch["nome"])} | {normalizar_nome(a) for a in ch.get("aliases", [])}
            candidatos = [c for c in inst.canais if c.tipo in tipos and c.id not in usados and normalizar_nome(c.nome) in nomes]
            candidatos.sort(key=lambda c: c.pai_id != cat_ids[cat["chave"]])  # prefere o que já está na categoria
            alvo_c = candidatos[0] if candidatos else None
            if alvo_c:
                usados.add(alvo_c.id)
            acoes.append(Acao("canal", ch["chave"], ch["nome"], "reaproveitar" if alvo_c else "criar", alvo_c.id if alvo_c else None))
    return acoes


# ---------------------------------------------------------------------------------------------------- aplicação
@dataclass
class Relatorio:
    simulado: bool
    criados: list[str] = field(default_factory=list)
    reaproveitados: list[str] = field(default_factory=list)
    adotados: list[str] = field(default_factory=list)
    mensagens: list[str] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)

    def texto(self) -> str:
        quando = "SIMULAÇÃO (nada foi alterado)" if self.simulado else "APLICADO"
        partes = [f"{quando}: {len(self.criados)} criados, {len(self.adotados)} adotados, {len(self.reaproveitados)} reaproveitados, {len(self.mensagens)} mensagens iniciais"]
        for rotulo, lista in (("criar", self.criados), ("adotar (renomear)", self.adotados), ("reaproveitar", self.reaproveitados), ("mensagens", self.mensagens), ("avisos", self.avisos)):
            if lista:
                partes.append(f"- {rotulo}: " + "; ".join(lista))
        return "\n".join(partes)


def instantaneo_de(guild: discord.Guild) -> Instantaneo:
    canais = []
    for c in guild.channels:
        if isinstance(c, discord.CategoryChannel):
            canais.append(CanalAtual(c.id, c.name, "categoria"))
        elif isinstance(c, discord.TextChannel):
            canais.append(CanalAtual(c.id, c.name, "texto", c.category_id))
        elif isinstance(c, discord.ForumChannel):
            canais.append(CanalAtual(c.id, c.name, "forum", c.category_id))
        elif isinstance(c, (discord.VoiceChannel, discord.StageChannel)):
            canais.append(CanalAtual(c.id, c.name, "voz", c.category_id))
        else:
            canais.append(CanalAtual(c.id, c.name, "outro", getattr(c, "category_id", None)))
    cargos = [CargoAtual(r.id, r.name, r.managed) for r in guild.roles if not r.is_default()]
    return Instantaneo(cargos, canais)


def permissoes_de(preset: str) -> discord.Permissions:
    kw = PRESETS[preset]
    assert not (set(kw) & PERMISSOES_PROIBIDAS)
    return discord.Permissions(**kw)


def cor_de(texto: str | None) -> discord.Colour:
    try:
        return discord.Colour(int((texto or "#99aab5").lstrip("#"), 16))
    except ValueError:
        return discord.Colour.default()


def sobreposicoes(vis: str, tipo: str, guild: discord.Guild, cargos: dict[str, discord.Role], extras: tuple[str, ...] | list[str] = ()) -> dict:
    """Overwrites do canal novo. Silenciado nunca fala, em qualquer canal criado. `extras` = cargos que contam como equipe SÓ neste canal/categoria."""
    ow: dict[Any, discord.PermissionOverwrite] = {}
    equipe = [cargos[k] for k in ("dono", "guardiao", "moderador", *extras) if k in cargos]
    voz = tipo == "voz"
    if vis == "leitura":
        ow[guild.default_role] = discord.PermissionOverwrite(send_messages=False, add_reactions=True, create_public_threads=False, create_private_threads=False)
        for r in equipe:
            ow[r] = discord.PermissionOverwrite(send_messages=True)
    elif vis == "equipe":
        ow[guild.default_role] = discord.PermissionOverwrite(view_channel=False)
        for r in equipe:
            ow[r] = discord.PermissionOverwrite(view_channel=True, send_messages=not voz or None, connect=True if voz else None)
    elif vis == "membros":
        ow[guild.default_role] = discord.PermissionOverwrite(view_channel=False)
        for r in [cargos[k] for k in ("membro",) if k in cargos] + equipe:
            ow[r] = discord.PermissionOverwrite(view_channel=True)
    if vis != "publica" and guild.me is not None:
        # o @everyone barrado vale também para o bot: sem esta permissão própria ele não vê o canal da equipe nem posta no canal só de leitura
        ow[guild.me] = discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True, read_message_history=True, **({"connect": True, "speak": True} if voz else {}))
    if "silenciado" in cargos and vis != "equipe":
        ow[cargos["silenciado"]] = discord.PermissionOverwrite(speak=False) if voz else discord.PermissionOverwrite(send_messages=False, add_reactions=False, create_public_threads=False, create_private_threads=False)
    return ow


async def aplicar(guild: discord.Guild, bp: dict, banco: Any, *, simular: bool = True, pausa: float = 0.4, variaveis: dict[str, str] | None = None) -> Relatorio:
    """Cria o que falta. Com `simular=True` só descreve. Nunca apaga, nunca altera permissão de canal/cargo que já existia."""
    problemas = validar_blueprint(bp)
    if problemas:
        raise ValueError("blueprint inválido: " + "; ".join(problemas))
    inst = instantaneo_de(guild)
    plano = planejar(inst, bp)
    rel = Relatorio(simulado=simular)
    for a in plano:
        rotulo = f"{a.tipo} «{a.nome}»"
        {"criar": rel.criados, "adotar": rel.adotados, "reaproveitar": rel.reaproveitados}[a.estado].append(rotulo)
    for cat in bp.get("categorias", []):
        for ch in cat.get("canais", []):
            if ch.get("mensagem") and (ch.get("tipo", "texto") != "voz") and (ch.get("tipo") != "forum" or ch["mensagem"].get("titulo")):  # post de fórum precisa de título
                rel.mensagens.append(ch["nome"])
    if simular:
        return rel

    razao = "Anúbis: estrutura do servidor"
    cargos: dict[str, discord.Role] = {}
    novos_cargos: set[str] = set()
    for a in (x for x in plano if x.tipo == "cargo"):
        spec = next(c for c in bp["cargos"] if c["chave"] == a.chave)
        role = guild.get_role(a.alvo_id) if a.alvo_id else None
        if role is None:
            role = await guild.create_role(name=spec["nome"], permissions=permissoes_de(spec.get("perms", "tag")), colour=cor_de(spec.get("cor")),
                                           hoist=bool(spec.get("exibir", False)), mentionable=bool(spec.get("mencionavel", False)), reason=razao)
            await asyncio.sleep(pausa)
            novos_cargos.add(a.chave)
        cargos[a.chave] = role
        await banco.set_config(f"cargo_{a.chave}", role.id)
    # só reordena o que ESTA execução criou: a hierarquia que o dono já montou nunca é mexida
    await _ordenar_cargos(guild, bp, {k: r for k, r in cargos.items() if k in novos_cargos}, rel)

    pai: discord.CategoryChannel | None = None
    categorias_atuais = {c.id: c for c in guild.channels}
    for cat in bp.get("categorias", []):
        a = next(x for x in plano if x.tipo == "categoria" and x.chave == cat["chave"])
        pai = categorias_atuais.get(a.alvo_id) if a.alvo_id else None
        if pai is None:
            pai = await guild.create_category(cat["nome"], overwrites=sobreposicoes(cat.get("visibilidade", "publica"), "texto", guild, cargos, cat.get("cargos_extra", [])), reason=razao)
            await asyncio.sleep(pausa)
            if cat.get("depois_de"):
                await _mover_depois(guild, pai, cat["depois_de"], rel, razao)
        elif a.estado == "adotar" and pai.name != cat["nome"]:
            await pai.edit(name=cat["nome"], reason=razao)  # só nomes de categoria padrão ("Canais de Texto"), nunca permissões
        await banco.set_config(f"categoria_{cat['chave']}", pai.id)
        for ch in cat.get("canais", []):
            ac = next(x for x in plano if x.tipo == "canal" and x.chave == ch["chave"])
            canal = categorias_atuais.get(ac.alvo_id) if ac.alvo_id else None
            vis = ch.get("visibilidade", cat.get("visibilidade", "publica"))
            if canal is None:
                ow = sobreposicoes(vis, ch.get("tipo", "texto"), guild, cargos, ch.get("cargos_extra", cat.get("cargos_extra", [])))
                if ch.get("tipo") == "voz":
                    canal = await guild.create_voice_channel(ch["nome"], category=pai, overwrites=ow, reason=razao)
                elif ch.get("tipo") == "forum":
                    try:
                        canal = await guild.create_forum(ch["nome"], category=pai, overwrites=ow, topic=ch.get("topico") or None, reason=razao)
                    except (discord.HTTPException, TypeError, AttributeError) as e:
                        rel.avisos.append(f"fórum «{ch['nome']}» virou canal de texto (servidor sem Comunidade: {type(e).__name__})")
                        canal = await guild.create_text_channel(ch["nome"], category=pai, overwrites=ow, topic=ch.get("topico") or None, reason=razao)
                else:
                    try:
                        canal = await guild.create_text_channel(ch["nome"], category=pai, overwrites=ow, topic=ch.get("topico") or None, news=ch.get("tipo") == "anuncio", reason=razao)
                    except (discord.HTTPException, TypeError) as e:
                        if ch.get("tipo") != "anuncio":
                            raise
                        rel.avisos.append(f"canal de anúncios «{ch['nome']}» virou texto comum (servidor sem Comunidade: {type(e).__name__})")
                        canal = await guild.create_text_channel(ch["nome"], category=pai, overwrites=ow, topic=ch.get("topico") or None, reason=razao)
                await asyncio.sleep(pausa)
                if ch.get("depois_de"):
                    await _mover_depois(guild, canal, ch["depois_de"], rel, razao)
            categorias_atuais[canal.id] = canal
            funcao = ch.get("funcao") or ch["chave"]
            await banco.set_config(f"canal_{funcao}", canal.id)
            if ch.get("mensagem") and isinstance(canal, discord.TextChannel):
                await _mensagem_inicial(canal, ch["chave"], ch["mensagem"], banco, rel, variaveis or {})
            elif ch.get("mensagem", {}).get("titulo") and isinstance(canal, discord.ForumChannel):
                await _post_inicial_forum(canal, ch["chave"], ch["mensagem"], banco, rel, variaveis or {})
    return rel


async def _mover_depois(guild: discord.Guild, novo: Any, referencia: str, rel: Relatorio, razao: str) -> None:
    """Põe um canal/categoria RECÉM-CRIADO logo depois de outro que já existe. Nunca move o que já estava no servidor."""
    eh_categoria = isinstance(novo, discord.CategoryChannel)
    alvo = next((c for c in guild.channels if c.id != novo.id and isinstance(c, discord.CategoryChannel) == eh_categoria
                 and (eh_categoria or getattr(c, "category_id", None) == getattr(novo, "category_id", None)) and normalizar_nome(c.name) == normalizar_nome(referencia)), None)
    if alvo is None:
        rel.avisos.append(f"não achei «{referencia}» para posicionar «{novo.name}»; ficou no fim")
        return
    try:
        await novo.move(after=alvo, reason=razao)
    except (discord.HTTPException, discord.Forbidden) as e:
        rel.avisos.append(f"não consegui posicionar «{novo.name}» depois de «{referencia}» ({type(e).__name__})")


async def _ordenar_cargos(guild: discord.Guild, bp: dict, cargos: dict[str, discord.Role], rel: Relatorio) -> None:
    """Põe os cargos do blueprint logo abaixo do cargo do bot, do mais alto (primeiro do blueprint) ao mais baixo."""
    me = guild.me
    if me is None:
        return
    teto = me.top_role.position - 1
    posicoes: dict[discord.Role, int] = {}
    for i, spec in enumerate(bp.get("cargos", [])):
        role = cargos.get(spec["chave"])
        if role is not None and role.position < me.top_role.position:  # só os que o bot consegue mexer
            posicoes[role] = max(1, teto - i)
    if posicoes:
        try:
            await guild.edit_role_positions(posicoes, reason="Anúbis: ordem dos cargos")
        except (discord.HTTPException, discord.Forbidden) as e:
            rel.avisos.append(f"não consegui ordenar os cargos ({type(e).__name__}); ajuste na mão arrastando o cargo do bot para cima")


async def _mensagem_inicial(canal: discord.TextChannel, chave: str, m: dict, banco: Any, rel: Relatorio, variaveis: dict[str, str]) -> None:
    """Posta a mensagem inicial uma vez só (o id fica no banco). Se o dono apagou, não reposta sozinho a menos que o id sumiu do banco."""
    guardado = await banco.get_config(f"msg_{chave}")
    if guardado:
        return
    texto = m.get("texto", "")
    for k, v in variaveis.items():
        texto = texto.replace("{" + k + "}", v)
    embed = discord.Embed(title=m.get("titulo") or None, description=texto[:4000], colour=cor_de(m.get("cor")))
    msg = await canal.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
    await banco.set_config(f"msg_{chave}", msg.id)


async def _post_inicial_forum(canal: discord.ForumChannel, chave: str, m: dict, banco: Any, rel: Relatorio, variaveis: dict[str, str]) -> None:
    """Fórum: a "mensagem inicial" vira o primeiro post (o título do blueprint é o título do post). Uma vez só; o id do post fica no banco."""
    if await banco.get_config(f"msg_{chave}"):
        return
    texto = m.get("texto", "")
    for k, v in variaveis.items():
        texto = texto.replace("{" + k + "}", v)
    embed = discord.Embed(description=texto[:4000], colour=cor_de(m.get("cor")))
    try:
        criado = await canal.create_thread(name=m["titulo"][:100], embed=embed, allowed_mentions=discord.AllowedMentions.none(), reason="Anúbis: post inicial do fórum")
    except (discord.HTTPException, TypeError) as e:
        rel.avisos.append(f"não consegui criar o post inicial do fórum «{canal.name}» ({type(e).__name__})")
        return
    await banco.set_config(f"msg_{chave}", criado.thread.id)


def hash_blueprint(bp: dict) -> str:
    import hashlib

    return hashlib.sha256(json.dumps(bp, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


async def vincular(guild: discord.Guild, bp: dict, banco: Any) -> int:
    """SÓ LÊ o servidor: acha o que já existe pelo blueprint e grava os ids na configuração do bot (canal_*, cargo_*, categoria_*). Não cria nem altera nada.
    Serve para o bot novo (banco vazio) já sair com tudo configurado num servidor que foi montado antes."""
    plano = planejar(instantaneo_de(guild), bp)
    funcoes = {ch["chave"]: ch.get("funcao") or ch["chave"] for cat in bp.get("categorias", []) for ch in cat.get("canais", [])}
    mensagens = {ch["chave"]: ch["mensagem"] for cat in bp.get("categorias", []) for ch in cat.get("canais", []) if ch.get("mensagem")}
    n = 0
    for a in plano:
        if a.alvo_id is None:
            continue
        chave = {"cargo": f"cargo_{a.chave}", "categoria": f"categoria_{a.chave}", "canal": f"canal_{funcoes.get(a.chave, a.chave)}"}[a.tipo]
        await banco.set_config(chave, a.alvo_id)
        n += 1
        if a.tipo == "canal" and a.chave in mensagens and not await banco.get_config(f"msg_{a.chave}"):
            achada = await _achar_mensagem_inicial(guild.get_channel(a.alvo_id), mensagens[a.chave], getattr(guild.me, "id", None))
            if achada:  # o servidor foi montado por outro caminho: não deixa o /criarcanais repostar a mensagem
                await banco.set_config(f"msg_{a.chave}", achada)
                n += 1
    return n


async def _achar_mensagem_inicial(canal: Any, m: dict, bot_id: int | None) -> int | None:
    """Procura nas últimas mensagens do canal a que o próprio bot postou com o título do blueprint. Sem permissão ou sem histórico: None."""
    titulo = m.get("titulo") or None
    if isinstance(canal, discord.ForumChannel) and titulo and bot_id is not None:  # fórum: procura o post do próprio bot, nos ativos e nos arquivados
        try:
            for t in canal.threads:
                if t.name == titulo[:100] and t.owner_id == bot_id:
                    return t.id
            async for t in canal.archived_threads(limit=25):
                if t.name == titulo[:100] and t.owner_id == bot_id:
                    return t.id
        except Exception:
            log.info("não consegui ler os posts do fórum para achar o post inicial")
        return None
    if canal is None or bot_id is None or not hasattr(canal, "history"):
        return None
    try:
        async for msg in canal.history(limit=15):
            if msg.author.id == bot_id and any(e.title == titulo for e in msg.embeds):
                return msg.id
    except Exception:  # sem acesso ao histórico (ou canal sem esse recurso): vincula sem a mensagem
        log.info("não consegui ler o histórico para achar a mensagem inicial")
    return None
