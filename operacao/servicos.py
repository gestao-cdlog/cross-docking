"""Regras de negócio. As telas (web e coletor) só chamam estas funções."""
import re
import socket
from dataclasses import dataclass, field
from datetime import timedelta

from django.contrib.auth import authenticate
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import (
    STAGING_PENDENCIAS,
    Carga,
    Ciclo,
    Cliente,
    Divergencia,
    Endereco,
    Evento,
    Leitura,
    NotaFiscal,
    OrdemRecebimento,
    Rota,
    Volume,
    proximo_codigo,
)
from .nfe import XmlInvalido, ler_nfe


class ErroOperacao(Exception):
    """Erro de regra de negócio, com mensagem para mostrar ao usuário."""


CHAVE_RE = re.compile(r"\d{44}")
ORDEM_PADRAO = ("nota__numero", "sequencia")
# no carregamento, a caixa bipada sai da primeira posição na ordem de caminhada (a que o coletor sugere)
ORDEM_SEPARACAO = ("staging", "nota__numero", "sequencia")



# ------------------------------------------------------------------ importação


@dataclass
class ResultadoImportacao:
    ciclos: list = field(default_factory=list)
    notas: int = 0
    volumes: int = 0
    duplicadas: list = field(default_factory=list)
    erros: list = field(default_factory=list)
    sem_rota: list = field(default_factory=list)
    sem_codigo: list = field(default_factory=list)
    volumes_diferentes: list = field(default_factory=list)
    clientes_novos: list = field(default_factory=list)


def importar_xmls(filial, usuario, arquivos):
    """Importa XML de NF-e em lote. Cria um ciclo por cliente (emitente) do lote.

    `arquivos` é uma lista de (nome, bytes).
    """
    resultado = ResultadoImportacao()
    por_emitente = {}
    for nome, conteudo in arquivos:
        try:
            dados = ler_nfe(conteudo)
        except XmlInvalido as erro:
            resultado.erros.append(f"{nome}: {erro}")
            continue
        if NotaFiscal.objects.filter(chave=dados.chave).exists() or any(
            d.chave == dados.chave for lista in por_emitente.values() for d in lista
        ):
            resultado.duplicadas.append(f"{nome} (NF {dados.numero})")
            continue
        por_emitente.setdefault((dados.emitente_cnpj, dados.emitente_nome), []).append(dados)

    agora = timezone.now()
    with transaction.atomic():
        for (cnpj, nome), lista in por_emitente.items():
            cliente, novo = Cliente.objects.get_or_create(
                cnpj=cnpj, defaults={"razao_social": nome or cnpj}
            )
            if novo:
                resultado.clientes_novos.append(cliente.razao_social)
            ciclo = Ciclo.objects.create(
                filial=filial,
                codigo=proximo_codigo(Ciclo, "CI"),
                cliente=cliente,
                importado_em=agora,
                importado_por=usuario,
                prazo_saida=timezone.localdate(agora) + timedelta(days=cliente.lead_time_dias),
            )
            resultado.ciclos.append(ciclo)
            for dados in lista:
                rota = Rota.para_cidade(filial, dados.cidade, dados.uf)
                nota = NotaFiscal.objects.create(
                    ciclo=ciclo,
                    chave=dados.chave,
                    numero=dados.numero,
                    serie=dados.serie,
                    emissao=dados.emissao,
                    destinatario=dados.destinatario,
                    destinatario_doc=dados.destinatario_doc,
                    cidade=dados.cidade,
                    uf=dados.uf,
                    qtd_volumes=dados.qtd_volumes,
                    peso_kg=dados.peso_kg,
                    valor=dados.valor,
                    rota=rota,
                    xml=dados.xml,
                )
                if rota is None:
                    resultado.sem_rota.append(f"NF {nota.numero} ({nota.cidade}/{nota.uf})")
                caixas = caixas_da_nota(dados)
                if caixas is None:
                    # sem código de caixa nos itens: volumes do transp/vol, bipados pela chave ou etiqueta CDLog
                    caixas = [{}] * dados.qtd_volumes
                    resultado.sem_codigo.append(f"NF {nota.numero}")
                elif len(caixas) != dados.qtd_volumes:
                    resultado.volumes_diferentes.append(f"NF {nota.numero} ({len(caixas)} caixas nos itens, {dados.qtd_volumes} no transporte)")
                Volume.objects.bulk_create(
                    Volume(nota=nota, sequencia=i, codigo=f"{nota.chave}-{i:03d}", **caixa)
                    for i, caixa in enumerate(caixas, start=1)
                )
                if len(caixas) != nota.qtd_volumes:
                    nota.qtd_volumes = len(caixas)
                    nota.save(update_fields=["qtd_volumes"])
                resultado.notas += 1
                resultado.volumes += len(caixas)
    return resultado


LIMITE_CAIXAS_ITEM = 5000


def caixas_da_nota(dados):
    """Caixas da nota a partir dos itens do XML (uCom CX ou FD, qCom = quantidade de caixas).

    Cada unidade inteira de qCom vira uma caixa com o cEAN do item. As frações
    (ex.: 0,25 CX de bonificação) vão juntas em "caixa mista" (o que sobra do qVol,
    mínimo 1), que pode ser bipada pelo código de qualquer item fracionado ou pela
    chave da NF-e.
    Devolve None quando algum item não tem código de barras (ex.: venda em KG):
    aí a nota usa os volumes do transporte e é bipada pela chave.
    """
    if not dados.itens:
        return None
    caixas, fracionados = [], []
    for item in dados.itens:
        codigo = item.ean or item.ean_trib
        if not codigo or item.quantidade <= 0:
            return None
        inteiras = int(item.quantidade)
        if inteiras > LIMITE_CAIXAS_ITEM:
            return None
        caixa = {"ean": item.ean, "ean_trib": item.ean_trib, "produto": item.codigo_produto[:60],
                 "descricao": item.descricao[:120], "outros_codigos": ""}
        caixas.extend([caixa] * inteiras)
        if item.quantidade > inteiras:
            fracionados.append(item)
    if fracionados:
        # quantas caixas mistas: o que sobra dos volumes do transporte (mínimo 1)
        n_mistas = max(1, dados.qtd_volumes - len(caixas))
        codigos = list(dict.fromkeys((i.ean or i.ean_trib) for i in fracionados))
        mista = {"ean": codigos[0], "ean_trib": "", "produto": "",
                 "descricao": f"Caixa mista ({len(fracionados)} item(ns) fracionado(s))",
                 "outros_codigos": " ".join(codigos[1:])[:255]}
        caixas.extend([mista] * n_mistas)
    return caixas or None


def reatribuir_rotas(ciclo):
    """Tenta de novo achar a rota das notas sem rota (depois de cadastrar a cidade)."""
    for nota in ciclo.notas.filter(rota__isnull=True):
        nota.rota = Rota.para_cidade(ciclo.filial, nota.cidade, nota.uf)
        if nota.rota:
            nota.save(update_fields=["rota"])


# ------------------------------------------------------------------ recebimento


def registrar_chegada(ciclo, placa, motorista, doca, usuario):
    if hasattr(ciclo, "ordem"):
        raise ErroOperacao(f"O ciclo {ciclo.codigo} já tem a ordem {ciclo.ordem.codigo}.")
    if doca.ocupacao():
        raise ErroOperacao(f"A doca {doca.codigo} está ocupada.")
    ordem = OrdemRecebimento.objects.create(
        filial=ciclo.filial,
        codigo=proximo_codigo(OrdemRecebimento, "OR"),
        ciclo=ciclo,
        placa=placa.upper().replace("-", "").strip(),
        motorista=motorista.strip(),
        doca=doca,
    )
    Evento.objects.create(tipo="chegada", descricao=f"Chegada do veículo {ordem.placa} na doca {doca.codigo}",
                          usuario=usuario, ordem=ordem)
    return ordem


def _momento(lido_em):
    """Aceita o horário do coletor (leituras feitas sem rede), dentro de 24 h."""
    agora = timezone.now()
    if lido_em and agora - timedelta(hours=24) <= lido_em <= agora + timedelta(minutes=5):
        return lido_em
    return agora


def _registrar_leitura(usuario, etapa, resultado, codigo, lido_em=None, **extra):
    momento = _momento(lido_em)
    equipe = usuario.equipe
    dia = equipe.dia_do_turno(momento) if equipe else timezone.localdate(momento)
    return Leitura.objects.create(
        usuario=usuario, equipe=equipe, dia_turno=dia, etapa=etapa, resultado=resultado,
        codigo_lido=codigo[:80], lido_em=momento, **extra,
    )


def _localizar(codigo, volumes, status_preferido, ordem=ORDEM_PADRAO):
    """Acha o volume bipado dentro de `volumes`.

    1. código interno do volume (etiqueta impressa pela CDLog);
    2. código da caixa vindo do XML (cEAN, cEANTrib ou cProd): pega a próxima caixa
       com esse código que ainda está em `status_preferido`; se não houver, devolve uma já lida;
    3. chave da NF-e (para nota sem código de caixa): idem, pela nota.
    """
    codigo = codigo.strip()
    if not codigo:
        return None
    vol = volumes.filter(codigo=codigo).first()
    if vol:
        return vol
    da_caixa = por_codigo_caixa(volumes, codigo, ordem)
    vol = da_caixa.filter(status__in=status_preferido).first() or da_caixa.first()
    if vol:
        return vol
    achado = CHAVE_RE.search(codigo)
    if achado:
        da_nota = volumes.filter(nota__chave=achado.group())
        return da_nota.filter(status__in=status_preferido).first() or da_nota.first()
    return None


def por_codigo_caixa(volumes, codigo, ordem=ORDEM_PADRAO):
    filtro = Q(ean=codigo) | Q(ean_trib=codigo) | Q(produto=codigo)
    if len(codigo) >= 8:
        filtro |= Q(outros_codigos__contains=codigo)
    return volumes.filter(filtro).order_by(*ordem)


def _desc(vol):
    texto = f"NF {vol.nota.numero} · cx {vol.sequencia}/{vol.nota.qtd_volumes}"
    return f"{texto} · {vol.descricao[:30]}" if vol.descricao else texto


def destino_staging(volume):
    if volume.status == Volume.PENDENCIA or volume.nota.rota is None:
        return STAGING_PENDENCIAS
    return volume.nota.rota.staging


def _contagem_ordem(ordem):
    vols = ordem.volumes()
    return {
        "lidos": vols.exclude(status__in=[Volume.ESPERADO, Volume.FALTA]).count(),
        "esperados": vols.count(),
    }


def bipar_recebimento(ordem, codigo, usuario, lido_em=None):
    if ordem.status not in (OrdemRecebimento.AGUARDANDO, OrdemRecebimento.EM_CONFERENCIA):
        raise ErroOperacao(f"A ordem {ordem.codigo} não está em conferência.")
    with transaction.atomic():
        if ordem.status == OrdemRecebimento.AGUARDANDO:
            ordem.status = OrdemRecebimento.EM_CONFERENCIA
            ordem.inicio_conferencia = timezone.now()
            ordem.save(update_fields=["status", "inicio_conferencia"])
        vol = _localizar(codigo, ordem.volumes().select_related("nota__rota"), [Volume.ESPERADO])
        if vol is None:
            outra = Volume.objects.filter(codigo=codigo.strip()).select_related("nota__ciclo").first()
            msg = (f"Volume do ciclo {outra.nota.ciclo.codigo}, não desta ordem." if outra
                   else "Etiqueta não pertence a esta ordem. Será listada como sobra.")
            _registrar_leitura(usuario, Leitura.RECEBIMENTO, Leitura.INVALIDA, codigo, lido_em, ordem=ordem, mensagem=msg)
            return {"cor": "vermelho", "titulo": "Volume não esperado", "linha1": codigo, "linha2": msg, **_contagem_ordem(ordem)}
        if vol.status != Volume.ESPERADO:
            _registrar_leitura(usuario, Leitura.RECEBIMENTO, Leitura.REPETIDA, codigo, lido_em, ordem=ordem, volume=vol)
            return {"cor": "amarelo", "titulo": "Já bipado", "linha1": _desc(vol),
                    "linha2": "Não conta de novo.", **_contagem_ordem(ordem)}
        vol.status = Volume.RECEBIDO
        vol.recebido_em = _momento(lido_em)
        vol.save(update_fields=["status", "recebido_em"])
        _marcar_descarga(ordem, vol.recebido_em)
        _registrar_leitura(usuario, Leitura.RECEBIMENTO, Leitura.OK, codigo, lido_em, ordem=ordem, volume=vol)
        destino = destino_staging(vol)
        if destino != STAGING_PENDENCIAS and Endereco.objects.filter(filial=ordem.filial, ativo=True).exists():
            destino = f"{destino} ou numa posição palete"
        rota = vol.nota.rota
        return {
            "cor": "verde",
            "titulo": f"{rota.codigo} {rota.nome}" if rota else "SEM ROTA",
            "linha1": f"{_desc(vol)} · {vol.nota.cidade}",
            "linha2": f"Guardar no {destino}",
            "volume": vol.codigo,
            **_contagem_ordem(ordem),
        }


def _marcar_descarga(ordem, momento):
    """Tempo de descarga do Controle de Recebimento: primeira e última caixa bipada (hora do coletor)."""
    mudou = []
    if ordem.inicio_descarga is None or momento < ordem.inicio_descarga:
        ordem.inicio_descarga = momento
        mudou.append("inicio_descarga")
    if ordem.fim_descarga is None or momento > ordem.fim_descarga:
        ordem.fim_descarga = momento
        mudou.append("fim_descarga")
    if mudou:
        ordem.save(update_fields=mudou)


def registrar_avaria(ordem, codigo, usuario, foto=None, observacao=""):
    vol = _localizar(codigo, ordem.volumes(), [Volume.ESPERADO, Volume.RECEBIDO])
    if vol is None:
        raise ErroOperacao("Volume não encontrado nesta ordem.")
    with transaction.atomic():
        if vol.status == Volume.ESPERADO:
            bipar_recebimento(ordem, vol.codigo, usuario)
            vol.refresh_from_db()
        vol.avaria = True
        vol.status = Volume.PENDENCIA
        vol.save(update_fields=["avaria", "status"])
        Divergencia.objects.create(tipo=Divergencia.AVARIA, ordem=ordem, volume=vol, codigo_lido=codigo,
                                   foto=foto, observacao=observacao, criada_por=usuario)
    return {"cor": "amarelo", "titulo": "Avaria registrada",
            "linha1": _desc(vol),
            "linha2": f"Levar para o staging {STAGING_PENDENCIAS}", **_contagem_ordem(ordem)}


def zpl_etiqueta(volume):
    nota = volume.nota
    rota = nota.rota.codigo if nota.rota else "SEM ROTA"
    return (
        "^XA^CI28^PW800^LL400"
        f"^FO30,25^A0N,40,40^FDNF {nota.numero} - VOL {volume.sequencia}/{nota.qtd_volumes}^FS"
        f"^FO30,75^A0N,28,28^FD{nota.destinatario[:40]}^FS"
        f"^FO30,110^A0N,28,28^FD{nota.cidade}/{nota.uf}   ROTA {rota}^FS"
        f"^FO30,160^BY2^BCN,140,Y,N,N^FD{volume.codigo}^FS"
        "^XZ"
    )


def enviar_zpl(ip, zpl):
    """Envia ZPL para uma Zebra na rede (porta 9100). Devolve se conseguiu."""
    if not ip:
        return False
    try:
        with socket.create_connection((ip, 9100), timeout=3) as conexao:
            conexao.sendall(zpl.encode("utf-8"))
        return True
    except OSError:
        return False


def imprimir_etiqueta(volume, doca):
    """Envia ZPL para a Zebra da doca. Devolve o ZPL e se imprimiu."""
    zpl = zpl_etiqueta(volume)
    return zpl, enviar_zpl(doca.impressora_ip, zpl)


def volume_sem_etiqueta(ordem, codigo, usuario, lido_em=None):
    """Bipa a chave da NF-e, recebe o próximo volume e imprime a etiqueta dele."""
    if not CHAVE_RE.search(codigo or ""):
        raise ErroOperacao("Bipe a chave da NF-e (44 dígitos).")
    resposta = bipar_recebimento(ordem, codigo, usuario, lido_em)
    if resposta["cor"] == "verde":
        vol = Volume.objects.get(codigo=resposta["volume"])
        _, impresso = imprimir_etiqueta(vol, ordem.doca)
        resposta["linha2"] += " · etiqueta " + ("impressa" if impresso else "NÃO impressa (ver impressora da doca)")
    return resposta


def finalizar_recebimento(ordem, usuario):
    if ordem.status not in (OrdemRecebimento.AGUARDANDO, OrdemRecebimento.EM_CONFERENCIA):
        raise ErroOperacao(f"A ordem {ordem.codigo} não está em conferência.")
    with transaction.atomic():
        faltas = list(ordem.volumes().filter(status=Volume.ESPERADO))
        lidos_ok = set(ordem.leituras.filter(resultado=Leitura.OK).values_list("codigo_lido", flat=True))
        sobras = sorted(set(
            ordem.leituras.filter(resultado=Leitura.INVALIDA).exclude(codigo_lido__in=lidos_ok)
            .values_list("codigo_lido", flat=True)
        ))
        for vol in faltas:
            Divergencia.objects.create(tipo=Divergencia.FALTA, ordem=ordem, volume=vol, codigo_lido=vol.codigo, criada_por=usuario)
        for codigo in sobras:
            Divergencia.objects.create(tipo=Divergencia.SOBRA, ordem=ordem, codigo_lido=codigo, criada_por=usuario)
        ordem.fim_conferencia = timezone.now()
        ordem.finalizada_por = usuario
        if faltas or sobras:
            ordem.status = OrdemRecebimento.COM_DIVERGENCIA
        else:
            _concluir_ordem(ordem)
        ordem.save()
    return {"faltas": len(faltas), "sobras": len(sobras), "lidos": _contagem_ordem(ordem)["lidos"], "status": ordem.get_status_display(),
            "descarga": texto_descarga(ordem)}


def texto_descarga(ordem):
    """Ex.: '14:02 às 14:47 (45 min)'."""
    if not ordem.inicio_descarga or not ordem.fim_descarga:
        return ""
    ini, fim = timezone.localtime(ordem.inicio_descarga), timezone.localtime(ordem.fim_descarga)
    minutos = int((fim - ini).total_seconds() // 60)
    duracao = f"{minutos // 60}h{minutos % 60:02d}" if minutos >= 60 else f"{minutos} min"
    return f"{ini:%H:%M} às {fim:%H:%M} ({duracao})"


def _concluir_ordem(ordem):
    ordem.status = OrdemRecebimento.CONCLUIDA
    ordem.concluida_em = timezone.now()
    ordem.ciclo.notas.filter(status=NotaFiscal.AGUARDANDO).update(status=NotaFiscal.NO_CD)


def aceitar_diferenca(ordem, supervisor, motivo):
    if ordem.status != OrdemRecebimento.COM_DIVERGENCIA:
        raise ErroOperacao("A ordem não está com divergência.")
    if not motivo.strip():
        raise ErroOperacao("Informe o motivo.")
    with transaction.atomic():
        for div in ordem.divergencias.filter(status=Divergencia.ABERTA, tipo__in=[Divergencia.FALTA, Divergencia.SOBRA]):
            _resolver(div, Divergencia.ACEITA, supervisor, motivo)
        _concluir_ordem(ordem)
        ordem.save()
        Evento.objects.create(tipo="aceite_divergencia", descricao=f"Diferença aceita na {ordem.codigo}",
                              motivo=motivo, usuario=supervisor, supervisor=supervisor, ordem=ordem)


def pedir_nova_bipagem(ordem, supervisor, motivo=""):
    if ordem.status != OrdemRecebimento.COM_DIVERGENCIA:
        raise ErroOperacao("A ordem não está com divergência.")
    with transaction.atomic():
        for div in ordem.divergencias.filter(status=Divergencia.ABERTA, tipo__in=[Divergencia.FALTA, Divergencia.SOBRA]):
            _resolver(div, Divergencia.LIBERADA, supervisor, "Reconferência pedida")
        ordem.status = OrdemRecebimento.EM_CONFERENCIA
        ordem.fim_conferencia = None
        ordem.save()
        Evento.objects.create(tipo="reconferencia", descricao=f"Nova bipagem pedida na {ordem.codigo}",
                              motivo=motivo, usuario=supervisor, supervisor=supervisor, ordem=ordem)


def _resolver(div, status, supervisor, motivo):
    div.status = status
    div.resolvida_por = supervisor
    div.resolvida_em = timezone.now()
    div.motivo = motivo
    div.save()
    if div.volume_id and div.tipo == Divergencia.FALTA and status == Divergencia.ACEITA:
        Volume.objects.filter(pk=div.volume_id, status=Volume.ESPERADO).update(status=Volume.FALTA)


def resolver_pendencia(div, acao, supervisor, motivo):
    """Pendências no web: aceitar (encerra) ou liberar (avaria volta ao fluxo)."""
    if div.status != Divergencia.ABERTA:
        raise ErroOperacao("Pendência já resolvida.")
    if not motivo.strip():
        raise ErroOperacao("Informe o motivo.")
    with transaction.atomic():
        if acao == "liberar" and div.tipo == Divergencia.AVARIA:
            _resolver(div, Divergencia.LIBERADA, supervisor, motivo)
            Volume.objects.filter(pk=div.volume_id, status=Volume.PENDENCIA).update(status=Volume.RECEBIDO)
        elif acao == "aceitar":
            _resolver(div, Divergencia.ACEITA, supervisor, motivo)
        else:
            raise ErroOperacao("Ação inválida para esta pendência.")
        ordem = div.ordem
        if ordem and ordem.status == OrdemRecebimento.COM_DIVERGENCIA and not ordem.divergencias.filter(
            status=Divergencia.ABERTA, tipo__in=[Divergencia.FALTA, Divergencia.SOBRA]
        ).exists():
            _concluir_ordem(ordem)
            ordem.save()


# ------------------------------------------------------------------ endereços (posições palete)


def gerar_enderecos(filial, ruas, predios, niveis, apartamentos):
    """Cria as posições em lote. Ex.: ruas 1–3, prédios 1–10, 4 níveis, 2 apartamentos = 240 posições."""
    novos = 0
    for rua in ruas:
        for predio in predios:
            for nivel in niveis:
                for apto in apartamentos:
                    _, criado = Endereco.objects.get_or_create(
                        filial=filial, rua=rua, predio=predio, nivel=nivel, apartamento=apto,
                        defaults={"codigo": Endereco.montar_codigo(rua, predio, nivel, apto)},
                    )
                    novos += criado
    return novos


def endereco_de(codigo, filial):
    return Endereco.objects.filter(filial=filial, codigo=codigo.strip(), ativo=True).first()


def guardar_em_endereco(endereco, codigo, usuario, lido_em=None):
    """Guarda a caixa numa posição palete. Qualquer caixa no CD pode ir para qualquer posição,
    menos avaria (vai para PENDENCIAS até o supervisor liberar)."""
    local = endereco.codigo
    candidatos = Volume.objects.filter(nota__ciclo__filial=endereco.filial).select_related("nota__rota")
    vol = candidatos.filter(codigo=codigo.strip()).first()
    if vol is None:
        # pelo código da caixa: a próxima ainda não guardada
        da_caixa = por_codigo_caixa(candidatos, codigo.strip())
        vol = da_caixa.filter(status=Volume.RECEBIDO).first()
        if vol is None and da_caixa.filter(status__in=Volume.NO_CD).exists():
            aqui = da_caixa.filter(staging=local, status=Volume.EM_STAGING).first()
            _registrar_leitura(usuario, Leitura.STAGING, Leitura.REPETIDA, codigo, lido_em, staging=local, volume=aqui)
            return {"cor": "amarelo", "titulo": "Nenhuma caixa deste código a guardar",
                    "linha1": aqui and _desc(aqui) or codigo,
                    "linha2": "Todas já estão guardadas. Para mudar de posição, bipe a etiqueta CDLog da caixa."}
        vol = vol or da_caixa.first()
    if vol is None:
        _registrar_leitura(usuario, Leitura.STAGING, Leitura.INVALIDA, codigo, lido_em, staging=local, mensagem="Volume desconhecido")
        return {"cor": "vermelho", "titulo": "Volume desconhecido", "linha1": codigo, "linha2": "Leve para Pendências e avise o supervisor."}
    if vol.status not in Volume.NO_CD:
        _registrar_leitura(usuario, Leitura.STAGING, Leitura.BLOQUEADA, codigo, lido_em, staging=local, volume=vol,
                           mensagem=f"Status {vol.get_status_display()}")
        return {"cor": "vermelho", "titulo": "Volume não está no CD", "linha1": _desc(vol), "linha2": f"Status: {vol.get_status_display()}"}
    if vol.status == Volume.PENDENCIA:
        _registrar_leitura(usuario, Leitura.STAGING, Leitura.BLOQUEADA, codigo, lido_em, staging=local, volume=vol, mensagem="Avaria")
        return {"cor": "vermelho", "titulo": "Volume com avaria", "linha1": _desc(vol), "linha2": f"Vai para {STAGING_PENDENCIAS}"}
    if vol.staging == local:
        _registrar_leitura(usuario, Leitura.STAGING, Leitura.REPETIDA, codigo, lido_em, staging=local, volume=vol)
        return {"cor": "amarelo", "titulo": "Já está nesta posição", "linha1": _desc(vol), "linha2": local}
    vol.staging = local
    vol.status = Volume.EM_STAGING
    vol.save(update_fields=["staging", "status"])
    _registrar_leitura(usuario, Leitura.STAGING, Leitura.OK, codigo, lido_em, staging=local, volume=vol)
    rota = vol.nota.rota
    return {"cor": "verde", "titulo": f"Guardado em {local}", "linha1": _desc(vol),
            "linha2": f"Rota {rota.codigo}" if rota else "Sem rota"}


def conteudo_local(codigo, filial):
    """Caixas no CD em um staging ou posição, agrupadas por produto."""
    from django.db.models import Count

    return (Volume.objects.filter(nota__ciclo__filial=filial, staging=codigo, status__in=Volume.NO_CD)
            .values("descricao", "ean").annotate(caixas=Count("id")).order_by("-caixas"))


def roteiro_separacao(carga):
    """Onde pegar as caixas que faltam carregar, na ordem de caminhada (código do endereço)."""
    from django.db.models import Count

    pendentes = carga.volumes().filter(status__in=[Volume.RECEBIDO, Volume.EM_STAGING, Volume.PENDENCIA])
    return list(pendentes.values("staging", "descricao", "ean").annotate(caixas=Count("id")).order_by("staging", "descricao"))


# ------------------------------------------------------------------ staging


def staging_valido(codigo, filial):
    """Código bipado na tela Armazenar: staging de rota, PENDENCIAS ou posição palete."""
    codigo = codigo.strip().upper()
    if codigo == STAGING_PENDENCIAS:
        return codigo
    rota = Rota.objects.filter(filial=filial, staging__iexact=codigo).first()
    if rota:
        return rota.staging
    endereco = endereco_de(codigo, filial)
    return endereco.codigo if endereco else None


def bipar_staging(staging, codigo, usuario, lido_em=None):
    filial = usuario.filial
    endereco = endereco_de(staging, filial)
    if endereco:
        return guardar_em_endereco(endereco, codigo, usuario, lido_em)
    staging = staging_valido(staging, filial)
    if staging is None:
        raise ErroOperacao("Código de staging ou posição desconhecido.")
    candidatos = Volume.objects.filter(nota__ciclo__filial=filial).select_related("nota__rota")
    # mesma caixa (mesmo código) pode ir para rotas diferentes: prefere a que é deste staging
    da_caixa = por_codigo_caixa(candidatos, codigo.strip())
    if staging == STAGING_PENDENCIAS:
        vol = (da_caixa.filter(status=Volume.PENDENCIA).exclude(staging=staging).first()
               or da_caixa.filter(status=Volume.RECEBIDO, nota__rota__isnull=True).first())
    else:
        vol = da_caixa.filter(status=Volume.RECEBIDO, nota__rota__staging=staging).first()
    vol = vol or _localizar(codigo, candidatos, [Volume.RECEBIDO])
    if vol is None:
        _registrar_leitura(usuario, Leitura.STAGING, Leitura.INVALIDA, codigo, lido_em, staging=staging, mensagem="Volume desconhecido")
        return {"cor": "vermelho", "titulo": "Volume desconhecido", "linha1": codigo, "linha2": "Leve para Pendências e avise o supervisor."}
    if vol.status not in Volume.NO_CD:
        _registrar_leitura(usuario, Leitura.STAGING, Leitura.BLOQUEADA, codigo, lido_em, staging=staging, volume=vol,
                           mensagem=f"Status {vol.get_status_display()}")
        return {"cor": "vermelho", "titulo": "Volume não está no CD", "linha1": f"NF {vol.nota.numero}",
                "linha2": f"Status: {vol.get_status_display()}"}
    certo = destino_staging(vol)
    if staging != certo:
        _registrar_leitura(usuario, Leitura.STAGING, Leitura.BLOQUEADA, codigo, lido_em, staging=staging, volume=vol,
                           mensagem=f"Staging errado; certo: {certo}")
        return {"cor": "vermelho", "titulo": "Staging errado", "linha1": _desc(vol),
                "linha2": f"O certo é {certo}"}
    if vol.staging == staging and vol.status in (Volume.EM_STAGING, Volume.PENDENCIA):
        _registrar_leitura(usuario, Leitura.STAGING, Leitura.REPETIDA, codigo, lido_em, staging=staging, volume=vol)
        return {"cor": "amarelo", "titulo": "Já está neste staging", "linha1": _desc(vol), "linha2": staging}
    vol.staging = staging
    if vol.status == Volume.RECEBIDO:
        vol.status = Volume.EM_STAGING
    vol.save(update_fields=["staging", "status"])
    _registrar_leitura(usuario, Leitura.STAGING, Leitura.OK, codigo, lido_em, staging=staging, volume=vol)
    return {"cor": "verde", "titulo": f"Guardado em {staging}",
            "linha1": _desc(vol), "linha2": vol.nota.destinatario[:40]}


# ------------------------------------------------------------------ cargas


def notas_disponiveis(rota):
    """Notas conferidas, sem pendência, da rota e fora de carga."""
    notas = NotaFiscal.objects.filter(
        rota=rota, carga__isnull=True, status=NotaFiscal.NO_CD,
        ciclo__ordem__status=OrdemRecebimento.CONCLUIDA,
    ).exclude(volumes__status__in=[Volume.ESPERADO, Volume.PENDENCIA]).select_related("ciclo__cliente").distinct()
    return notas.order_by("ciclo__prazo_saida", "numero")


def criar_carga(filial, rota, veiculo, motorista, doca, usuario):
    if doca.ocupacao():
        raise ErroOperacao(f"A doca {doca.codigo} está ocupada.")
    return Carga.objects.create(filial=filial, codigo=proximo_codigo(Carga, "CG"), rota=rota, veiculo=veiculo,
                                motorista=motorista, doca=doca, criada_por=usuario)


def definir_notas(carga, ids):
    if carga.status != Carga.EM_MONTAGEM:
        raise ErroOperacao("Só dá para mudar as notas com a carga em montagem.")
    with transaction.atomic():
        carga.notas.exclude(pk__in=ids).update(carga=None)
        notas_disponiveis(carga.rota).filter(pk__in=ids).update(carga=carga)


def liberar_carga(carga, usuario):
    if carga.status != Carga.EM_MONTAGEM:
        raise ErroOperacao("A carga não está em montagem.")
    if not carga.notas.exists():
        raise ErroOperacao("Marque ao menos uma nota.")
    carga.status = Carga.LIBERADA
    carga.liberada_em = timezone.now()
    carga.save()
    Evento.objects.create(tipo="carga_liberada", descricao=f"Carga {carga.codigo} liberada para o coletor", usuario=usuario, carga=carga)


def voltar_para_montagem(carga, usuario):
    if carga.status != Carga.LIBERADA:
        raise ErroOperacao("Só volta para montagem a carga liberada e ainda não bipada.")
    carga.status = Carga.EM_MONTAGEM
    carga.liberada_em = None
    carga.save()


def _contagem_carga(carga):
    vols = carga.volumes().exclude(status=Volume.FALTA)
    return {"lidos": vols.filter(status=Volume.CARREGADO).count(), "esperados": vols.count()}


def bipar_carregamento(carga, codigo, usuario, lido_em=None):
    if carga.status not in (Carga.LIBERADA, Carga.EM_CARREGAMENTO) or carga.fim_carregamento:
        raise ErroOperacao(f"A carga {carga.codigo} não está liberada para carregamento.")
    with transaction.atomic():
        if carga.status == Carga.LIBERADA:
            carga.status = Carga.EM_CARREGAMENTO
            carga.inicio_carregamento = timezone.now()
            carga.save(update_fields=["status", "inicio_carregamento"])
        vol = _localizar(codigo, carga.volumes().select_related("nota"), [Volume.RECEBIDO, Volume.EM_STAGING], ORDEM_SEPARACAO)
        if vol is None or vol.status == Volume.FALTA:
            outra = Volume.objects.filter(codigo=codigo.strip()).select_related("nota__carga").first()
            msg = (f"É da carga {outra.nota.carga.codigo}." if outra and outra.nota.carga
                   else "Não pertence a esta carga.")
            _registrar_leitura(usuario, Leitura.CARREGAMENTO, Leitura.INVALIDA, codigo, lido_em, carga=carga, mensagem=msg)
            return {"cor": "vermelho", "titulo": "Volume de outra carga", "linha1": codigo, "linha2": msg + " Não carregue.",
                    **_contagem_carga(carga)}
        if vol.status == Volume.CARREGADO:
            _registrar_leitura(usuario, Leitura.CARREGAMENTO, Leitura.REPETIDA, codigo, lido_em, carga=carga, volume=vol)
            return {"cor": "amarelo", "titulo": "Já carregado", "linha1": _desc(vol),
                    "linha2": "Não conta de novo.", **_contagem_carga(carga)}
        vol.status = Volume.CARREGADO
        vol.save(update_fields=["status"])
        _registrar_leitura(usuario, Leitura.CARREGAMENTO, Leitura.OK, codigo, lido_em, carga=carga, volume=vol,
                           staging=vol.staging)
        origem = f"Saiu de {vol.staging} · " if vol.staging else ""
        return {"cor": "verde", "titulo": "Carregado", "linha1": _desc(vol),
                "linha2": origem + vol.nota.destinatario[:30], **_contagem_carga(carga)}


def faltas_carregamento(carga):
    return carga.volumes().exclude(status__in=[Volume.CARREGADO, Volume.FALTA]).select_related("nota")


def finalizar_carregamento(carga, usuario, supervisor=None, motivo=""):
    if carga.status != Carga.EM_CARREGAMENTO or carga.fim_carregamento:
        raise ErroOperacao("A carga não está em carregamento.")
    faltando = list(faltas_carregamento(carga))
    if faltando and supervisor is None:
        notas = sorted({v.nota.numero for v in faltando})
        return {"precisa_autorizacao": True, "faltam": len(faltando), "notas": notas}
    with transaction.atomic():
        if faltando:
            if not motivo.strip():
                raise ErroOperacao("Informe o motivo da saída com falta.")
            for nota in {v.nota for v in faltando}:
                nota.volumes.filter(status=Volume.CARREGADO).update(status=Volume.EM_STAGING)
                nota.carga = None
                nota.save(update_fields=["carga"])
                Evento.objects.create(tipo="saida_com_falta", descricao=f"NF {nota.numero} retirada da carga {carga.codigo} por falta de volume",
                                      motivo=motivo, usuario=usuario, supervisor=supervisor, nota=nota, carga=carga)
        carga.fim_carregamento = timezone.now()
        carga.carregamento_por = usuario
        carga.save(update_fields=["fim_carregamento", "carregamento_por"])
    return {"precisa_autorizacao": False, "retiradas": len({v.nota_id for v in faltando}), **_contagem_carga(carga)}


def fechar_carga(carga, lacre, usuario):
    if carga.status != Carga.EM_CARREGAMENTO or not carga.fim_carregamento:
        raise ErroOperacao("O carregamento ainda não foi finalizado no coletor.")
    if not lacre.strip():
        raise ErroOperacao("Informe o lacre.")
    if not carga.notas.exists():
        raise ErroOperacao("A carga ficou sem notas.")
    agora = timezone.now()
    with transaction.atomic():
        carga.lacre = lacre.strip()
        carga.status = Carga.EXPEDIDA
        carga.expedida_em = agora
        carga.save()
        carga.volumes().filter(status=Volume.CARREGADO).update(status=Volume.EXPEDIDO, expedido_em=agora, staging="")
        carga.notas.update(status=NotaFiscal.EXPEDIDA)
        Evento.objects.create(tipo="carga_expedida", descricao=f"Carga {carga.codigo} expedida, lacre {carga.lacre}", usuario=usuario, carga=carga)


# ------------------------------------------------------------------ exceções no coletor


def autenticar_supervisor(login, senha):
    usuario = authenticate(username=login, password=senha)
    if usuario is None or not usuario.is_supervisor:
        raise ErroOperacao("Login de supervisor inválido.")
    return usuario


def desfazer_bipagem(codigo, usuario, supervisor, motivo, ordem=None, carga=None):
    if not motivo.strip():
        raise ErroOperacao("Informe o motivo.")
    with transaction.atomic():
        if ordem is not None:
            vol = _localizar(codigo, ordem.volumes(), [Volume.RECEBIDO, Volume.EM_STAGING])
            if vol is None or vol.status not in (Volume.RECEBIDO, Volume.EM_STAGING):
                raise ErroOperacao("Volume não está recebido nesta ordem.")
            vol.status, vol.staging, vol.recebido_em = Volume.ESPERADO, "", None
            vol.save(update_fields=["status", "staging", "recebido_em"])
        elif carga is not None:
            vol = _localizar(codigo, carga.volumes(), [Volume.CARREGADO])
            if vol is None or vol.status != Volume.CARREGADO:
                raise ErroOperacao("Volume não está carregado nesta carga.")
            vol.status = Volume.EM_STAGING if vol.staging else Volume.RECEBIDO
            vol.save(update_fields=["status"])
        else:
            raise ErroOperacao("Escolha a ordem ou a carga.")
        Evento.objects.create(tipo="desfazer_bipagem", descricao=f"Bipagem desfeita do volume {vol.codigo}",
                              motivo=motivo, usuario=usuario, supervisor=supervisor, volume=vol, ordem=ordem, carga=carga)
    return vol

