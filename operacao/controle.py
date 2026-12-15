"""Controle de Recebimento: o documento da carga recebida que vai para o cliente.

Segue o modelo em papel da CDLog (Controle de Recebimento): chegada, descarga,
embarcador, dados da carga, paletes, ocorrências/divergências e lançamentos.
O que o sistema sabe (XML das notas, ordem, coletor) vem preenchido; o resto o
supervisor completa na tela do recebimento.
"""
import io
from collections import OrderedDict
from decimal import Decimal

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db.models import Count, Sum
from django.template.loader import render_to_string
from django.utils import timezone

from .models import Divergencia, Leitura, OcorrenciaSSW
from .nfe import dados_complementares
from .servicos import ErroOperacao, texto_descarga

def codigos_ssw():
    """Código e descrição da ocorrência no SSW por tipo. Padrão da CDLog: falta 41, avaria 53 (ajustável no .env)."""
    return {
        Divergencia.FALTA: (settings.SSW_CODIGO_FALTA, "FALTA DE MERCADORIA"),
        Divergencia.AVARIA: (settings.SSW_CODIGO_AVARIA, "MERCADORIA AVARIADA"),
    }
MOTIVO = {Divergencia.FALTA: "Falta", Divergencia.AVARIA: "Avaria", Divergencia.SOBRA: "Sobra"}


def _divergencias_validas(ordem):
    """Faltas e sobras que ficaram (as liberadas para nova bipagem não contam) e todas as avarias."""
    return (ordem.divergencias.exclude(status=Divergencia.LIBERADA, tipo__in=[Divergencia.FALTA, Divergencia.SOBRA])
            .select_related("volume__nota").order_by("tipo", "volume__nota__numero", "volume__produto"))


def linhas_ocorrencia(ordem):
    """Tabela OCORRÊNCIAS / DIVERGÊNCIAS: código, produto, quantidade de caixas, nota e motivo."""
    grupos = OrderedDict()
    for div in _divergencias_validas(ordem):
        vol = div.volume
        if vol is not None:
            nota = vol.nota
            chave = (div.tipo, nota.pk, vol.ean or vol.produto, vol.descricao)
            linha = grupos.setdefault(chave, {
                "tipo": div.tipo, "codigo": vol.produto or vol.ean or "—",
                "produto": vol.descricao or "Volume sem descrição", "quant": 0,
                "nota": nota, "motivo": MOTIVO[div.tipo], "obs": [],
            })
        else:  # sobra: só o código bipado, sem nota
            chave = (div.tipo, None, div.codigo_lido, "")
            linha = grupos.setdefault(chave, {
                "tipo": div.tipo, "codigo": div.codigo_lido, "produto": "Não pertence à carga",
                "quant": 0, "nota": None, "motivo": MOTIVO[div.tipo], "obs": [],
            })
        linha["quant"] += 1
        if div.observacao and div.observacao not in linha["obs"]:
            linha["obs"].append(div.observacao)
    for linha in grupos.values():
        if linha["obs"]:
            linha["motivo"] += ": " + "; ".join(linha["obs"])
    return list(grupos.values())


def notas_com_ocorrencia(ordem, linhas=None):
    """Uma entrada por NF-e e tipo (falta/avaria): é o que vai para o SSW."""
    resultado = OrderedDict()
    for linha in linhas if linhas is not None else linhas_ocorrencia(ordem):
        if linha["nota"] is None or linha["tipo"] not in (Divergencia.FALTA, Divergencia.AVARIA):
            continue
        item = resultado.setdefault((linha["nota"].pk, linha["tipo"]), {
            "nota": linha["nota"], "tipo": linha["tipo"], "motivo": MOTIVO[linha["tipo"]], "caixas": 0, "itens": [],
        })
        item["caixas"] += linha["quant"]
        item["itens"].append(f"{linha['quant']} cx {linha['codigo']} {linha['produto']}".strip())
    return list(resultado.values())


def conferentes(ordem):
    nomes = (Leitura.objects.filter(ordem=ordem, etapa=Leitura.RECEBIMENTO, resultado=Leitura.OK)
             .values("usuario__nome", "usuario__username").annotate(n=Count("id")).order_by("-n"))
    return ", ".join(n["usuario__nome"] or n["usuario__username"] for n in nomes)


def dados_controle(ordem):
    """Tudo o que vai no documento. Campos vazios ficam para o supervisor preencher."""
    notas = ordem.ciclo.notas.all()
    totais = notas.aggregate(peso=Sum("peso_kg"), valor=Sum("valor"), volumes=Sum("qtd_volumes"), n=Count("id"))
    primeira = notas.order_by("numero").first()
    extras = dados_complementares(primeira.xml) if primeira and primeira.xml else {"origem": "", "transportadora": ""}
    linhas = linhas_ocorrencia(ordem)
    return {
        "ordem": ordem,
        "cliente": ordem.ciclo.cliente,
        "origem": extras["origem"],
        "transportadora": ordem.transportadora or extras["transportadora"],
        "peso": totais["peso"] or Decimal("0"),
        "valor": totais["valor"] or Decimal("0"),
        "volumes": totais["volumes"] or 0,
        "qtd_notas": totais["n"] or 0,
        "descarga": texto_descarga(ordem),
        "linhas": linhas,
        "notas_ocorrencia": notas_com_ocorrencia(ordem, linhas),
        "tem_ocorrencia": bool(linhas),
        "conferente": conferentes(ordem),
        "ocorrencias_ssw": list(ordem.ocorrencias_ssw.select_related("nota")),
        "codigo_falta": settings.SSW_CODIGO_FALTA,
        "codigo_avaria": settings.SSW_CODIGO_AVARIA,
    }


# ------------------------------------------------------------------ PDF


def _fmt(valor, casas=2):
    texto = f"{valor:,.{casas}f}"
    return texto.replace(",", "X").replace(".", ",").replace("X", ".")


def pdf_controle(ordem):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    d = dados_controle(ordem)
    local = timezone.localtime
    data = lambda m: local(m).strftime("%d/%m/%Y") if m else "____/____/____"  # noqa: E731
    hora = lambda m: local(m).strftime("%H:%M") if m else "____:____"  # noqa: E731

    base = ParagraphStyle("b", fontName="Helvetica", fontSize=8.5, leading=10.5)
    neg = ParagraphStyle("n", parent=base, fontName="Helvetica-Bold")
    titulo = ParagraphStyle("t", parent=base, fontName="Helvetica-Bold", fontSize=13, alignment=1, leading=16)
    secao = ParagraphStyle("s", parent=neg, alignment=1, textColor=colors.white)
    P = lambda txt, st=base: Paragraph(str(txt), st)  # noqa: E731
    C = lambda rot, val: P(f"<b>{rot}:</b> {val if val not in (None, '') else ''}")  # noqa: E731

    largura = A4[0] - 24 * mm
    grade = TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#9AA3AF")),
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)])

    def faixa(texto):
        t = Table([[P(texto, secao)]], colWidths=[largura])
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#1F3A5F")),
                               ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
        return t

    def linha(*celulas, larguras=None):
        n = len(celulas)
        t = Table([list(celulas)], colWidths=larguras or [largura / n] * n)
        t.setStyle(grade)
        return t

    o = ordem
    placa = o.placa + (f" / {o.placa_carreta}" if o.placa_carreta else "")
    cub = f"{_fmt(o.cubagem_m3, 3)} m³" if o.cubagem_m3 is not None else ""
    marca = lambda v: "X" if v else "&nbsp;&nbsp;"  # noqa: E731
    hist = [
        P("CONTROLE DE RECEBIMENTO", titulo),
        P(f"CDLog Logística · {o.filial} · ordem {o.codigo} · ciclo {o.ciclo.codigo} · doca {o.doca}", ParagraphStyle("c", parent=base, alignment=1, textColor=colors.HexColor("#5B6573"))),
        Spacer(1, 4 * mm),
        linha(C("Data da chegada", data(o.chegada)), C("Horário da chegada", hora(o.chegada))),
        faixa("DESCARGA"),
        linha(C("Hora início", hora(o.inicio_descarga)), C("Hora final", hora(o.fim_descarga)),
              C("Data da saída", o.saida.strftime("%d/%m/%Y") if o.saida else "____/____/____")),
        faixa("EMBARCADOR"),
        linha(C("Cliente", f"{d['cliente'].razao_social} ({d['cliente'].cnpj})")),
        linha(C("Origem", d["origem"])),
        faixa("DADOS DA CARGA"),
        linha(C("Motorista", o.motorista), C("Transp.", d["transportadora"])),
        linha(C("Veículo", o.tipo_veiculo), C("Placa", placa)),
        linha(C("Peso", f"{_fmt(d['peso'], 3)} kg"), C("Valor da carga", f"R$ {_fmt(d['valor'])}")),
        linha(C("Transporte", o.transporte), C("Cubagem", cub)),
        linha(C("Volumes", d["volumes"]), C("Quant. NF-e", d["qtd_notas"]), C("Lacre", o.lacre)),
        linha(P(f"<b>Carga:</b> ({marca(o.tipo_carga == 'PAL')}) PALETIZADA &nbsp; ({marca(o.tipo_carga == 'BAT')}) BATIDA"),
              P(f"<b>Total de paletes:</b> ({o.paletes_pbr or '&nbsp;&nbsp;'}) PBR &nbsp; ({o.paletes_chep or '&nbsp;&nbsp;'}) CHEP &nbsp; "
                f"({o.paletes_descartaveis or '&nbsp;&nbsp;'}) DESCARTÁVEL &nbsp; ({o.paletes_quebrados or '&nbsp;&nbsp;'}) QUEBRADOS"),
              larguras=[largura * 0.32, largura * 0.68]),
        faixa(f"OCORRÊNCIAS / DIVERGÊNCIAS &nbsp;&nbsp; ({marca(d['tem_ocorrencia'])}) SIM &nbsp; ({marca(not d['tem_ocorrencia'])}) NÃO"),
    ]
    cab = [P(t, neg) for t in ("CÓDIGO", "PRODUTO", "QUANT", "NOTA", "MOTIVO")]
    corpo = [[P(l["codigo"]), P(l["produto"]), P(l["quant"]), P(l["nota"].numero if l["nota"] else "—"), P(l["motivo"])]
             for l in d["linhas"]] or [[P(""), P("Sem ocorrências"), P(""), P(""), P("")]]
    tab = Table([cab] + corpo, colWidths=[28 * mm, 70 * mm, 16 * mm, 22 * mm, largura - 136 * mm], repeatRows=1)
    tab.setStyle(grade)
    hist += [tab, Spacer(1, 14 * mm)]
    assinatura = Table([[P(f"________________________________<br/>Conferente: {d['conferente']}", ParagraphStyle("a", parent=base, alignment=1)),
                         P(f"________________________________<br/>Motorista: {o.motorista}", ParagraphStyle("a", parent=base, alignment=1))]],
                       colWidths=[largura / 2] * 2)
    hist += [assinatura, Spacer(1, 6 * mm),
             P(f"<b>Lançamentos:</b> ({marca(o.lancado_kpi)}) KPI &nbsp;&nbsp; ({marca(o.lancado_paletes)}) Controle de Paletes "
               f"&nbsp;&nbsp; ({marca(o.email_enviado_em)}) Enviado e-mail"),
             Spacer(1, 3 * mm),
             P(f"Emitido em {local(timezone.now()):%d/%m/%Y %H:%M}", ParagraphStyle("r", parent=base, fontSize=7, textColor=colors.HexColor("#5B6573")))]
    buffer = io.BytesIO()
    SimpleDocTemplate(buffer, pagesize=A4, leftMargin=12 * mm, rightMargin=12 * mm, topMargin=12 * mm, bottomMargin=12 * mm,
                      title=f"Controle de Recebimento {o.codigo}", author="CDLog Logística").build(hist)
    return buffer.getvalue()


# ------------------------------------------------------------------ e-mail


def enviar_email(ordem, usuario):
    """Manda o Controle de Recebimento (PDF) aos e-mails do cliente, com o resumo da ocorrência no corpo."""
    cliente = ordem.ciclo.cliente
    destinos = cliente.lista_emails()
    if not destinos:
        raise ErroOperacao(f"Cadastre os e-mails de ocorrência do cliente {cliente.razao_social} (Cadastros > Clientes).")
    d = dados_controle(ordem)
    situacao = "com ocorrência" if d["tem_ocorrencia"] else "sem ocorrência"
    assunto = f"Controle de Recebimento {ordem.codigo} · {cliente.razao_social} · {situacao}"
    texto = render_to_string("operacao/email_controle.txt", d)
    html = render_to_string("operacao/email_controle.html", d)
    msg = EmailMultiAlternatives(assunto, texto, settings.DEFAULT_FROM_EMAIL, destinos,
                                 reply_to=[settings.EMAIL_RESPONDER_PARA] if settings.EMAIL_RESPONDER_PARA else None)
    msg.attach_alternative(html, "text/html")
    msg.attach(f"controle-recebimento-{ordem.codigo}.pdf", pdf_controle(ordem), "application/pdf")
    try:
        msg.send()
    except Exception as erro:  # SMTP fora do ar, senha errada...
        raise ErroOperacao(f"Não foi possível enviar o e-mail: {erro}") from erro
    ordem.email_enviado_em = timezone.now()
    ordem.email_enviado_para = ", ".join(destinos)[:500]
    ordem.save(update_fields=["email_enviado_em", "email_enviado_para"])
    from .models import Evento

    Evento.objects.create(tipo="email_controle", descricao=f"Controle de Recebimento {ordem.codigo} enviado por e-mail",
                          motivo=ordem.email_enviado_para[:200], usuario=usuario, ordem=ordem)
    return destinos


# ------------------------------------------------------------------ SSW


def preparar_ocorrencias_ssw(ordem):
    """Cria (ou atualiza, se ainda não foi enviada) uma ocorrência por NF-e e tipo."""
    agora = timezone.localtime()
    vistas = set()
    for item in notas_com_ocorrencia(ordem):
        codigo, descricao = codigos_ssw()[item["tipo"]]
        complemento = (f"Recebimento CDLog {ordem.codigo} em {agora:%d/%m/%Y}: {item['motivo'].lower()} de "
                       f"{item['caixas']} cx. " + "; ".join(item["itens"]))[:500]
        oc, criada = OcorrenciaSSW.objects.get_or_create(
            ordem=ordem, nota=item["nota"], tipo=item["tipo"],
            defaults={"codigo_ssw": codigo, "descricao": descricao, "complemento": complemento},
        )
        if not criada and oc.status != OcorrenciaSSW.ENVIADA and oc.complemento != complemento:
            oc.complemento = complemento
            oc.save(update_fields=["complemento"])
        vistas.add(oc.pk)
    # divergência que deixou de existir (ex.: falta liberada para nova bipagem) e ainda não foi enviada
    ordem.ocorrencias_ssw.exclude(pk__in=vistas).exclude(status=OcorrenciaSSW.ENVIADA).delete()
    return list(ordem.ocorrencias_ssw.select_related("nota"))


def enviar_ocorrencias_ssw(ordem, usuario):
    from . import ssw_api

    if ordem.status in (ordem.AGUARDANDO, ordem.EM_CONFERENCIA):
        raise ErroOperacao("Finalize a conferência antes de enviar as ocorrências ao SSW.")
    ocorrencias = preparar_ocorrencias_ssw(ordem)
    pendentes = [o for o in ocorrencias if o.status != OcorrenciaSSW.ENVIADA]
    if not pendentes:
        raise ErroOperacao("Não há ocorrência de falta ou avaria para enviar." if not ocorrencias
                           else "Todas as ocorrências já foram enviadas ao SSW.")
    enviadas = erros = 0
    for oc in pendentes:
        ok = ssw_api.enviar_ocorrencia(oc)
        oc.enviada_por = usuario
        oc.save()
        enviadas += ok
        erros += not ok
    return {"enviadas": enviadas, "erros": erros}
