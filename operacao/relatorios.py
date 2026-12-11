"""Os cinco relatórios. Cada um devolve (cabeçalho, linhas) e vira tabela ou Excel."""
from collections import defaultdict

from django.db.models import Count, Min
from django.db.models.functions import TruncDate
from django.shortcuts import render
from django.utils import timezone

from .models import Carga, Divergencia, Leitura, OrdemRecebimento, Volume
from .util import excel, intervalo_datetime, periodo, supervisor

RELATORIOS = {
    "entradas-saidas": "Entradas x saídas",
    "produtividade": "Produtividade por operador",
    "parados": "Volumes parados",
    "divergencias": "Divergências",
    "tempo-cd": "Tempo no CD",
}


def entradas_saidas(filial, de, ate):
    inicio, fim = intervalo_datetime(de, ate)
    tz = timezone.get_current_timezone()
    base = Volume.objects.filter(nota__ciclo__filial=filial)
    dados = defaultdict(lambda: {"notas_in": set(), "vol_in": 0, "notas_out": set(), "vol_out": 0})
    for v in base.filter(recebido_em__gte=inicio, recebido_em__lt=fim).annotate(dia=TruncDate("recebido_em", tzinfo=tz)) \
            .values("dia", "nota__ciclo__cliente__razao_social", "nota_id"):
        d = dados[(v["dia"], v["nota__ciclo__cliente__razao_social"])]
        d["notas_in"].add(v["nota_id"])
        d["vol_in"] += 1
    for v in base.filter(expedido_em__gte=inicio, expedido_em__lt=fim).annotate(dia=TruncDate("expedido_em", tzinfo=tz)) \
            .values("dia", "nota__ciclo__cliente__razao_social", "nota_id"):
        d = dados[(v["dia"], v["nota__ciclo__cliente__razao_social"])]
        d["notas_out"].add(v["nota_id"])
        d["vol_out"] += 1
    linhas = [[dia, cliente, len(d["notas_in"]), d["vol_in"], len(d["notas_out"]), d["vol_out"]]
              for (dia, cliente), d in sorted(dados.items(), key=lambda x: (x[0][0], x[0][1]), reverse=True)]
    return ["Dia", "Cliente", "Notas recebidas", "Volumes recebidos", "Notas expedidas", "Volumes expedidos"], linhas


def produtividade(filial, de, ate):
    """Por operador, dia do turno e equipe. A equipe vem do cadastro do usuário."""
    leituras = Leitura.objects.filter(usuario__filial=filial, dia_turno__gte=de, dia_turno__lte=ate, resultado=Leitura.OK)
    grupos = defaultdict(lambda: {
        "vol": defaultdict(int), "notas": defaultdict(set), "primeira": None, "ultima": None,
        "ordens": [], "cargas": [],
    })
    for lei in leituras.select_related("usuario", "equipe", "volume").order_by("lido_em"):
        g = grupos[(lei.usuario, lei.dia_turno, lei.equipe)]
        g["vol"][lei.etapa] += 1
        if lei.volume_id:
            g["notas"][lei.etapa].add(lei.volume.nota_id)
        g["primeira"] = g["primeira"] or lei.lido_em
        g["ultima"] = lei.lido_em

    def dia_de(usuario, momento):
        return usuario.equipe.dia_do_turno(momento) if usuario.equipe else timezone.localdate(momento)

    for o in OrdemRecebimento.objects.filter(filial=filial, finalizada_por__isnull=False, inicio_conferencia__isnull=False,
                                             fim_conferencia__isnull=False).select_related("finalizada_por__equipe"):
        dia = dia_de(o.finalizada_por, o.fim_conferencia)
        if de <= dia <= ate:
            grupos[(o.finalizada_por, dia, o.finalizada_por.equipe)]["ordens"].append(o.fim_conferencia - o.inicio_conferencia)
    for c in Carga.objects.filter(filial=filial, carregamento_por__isnull=False, inicio_carregamento__isnull=False,
                                  fim_carregamento__isnull=False).select_related("carregamento_por__equipe"):
        dia = dia_de(c.carregamento_por, c.fim_carregamento)
        if de <= dia <= ate:
            grupos[(c.carregamento_por, dia, c.carregamento_por.equipe)]["cargas"].append(c.fim_carregamento - c.inicio_carregamento)

    def media_min(lista):
        return round(sum(t.total_seconds() for t in lista) / len(lista) / 60, 1) if lista else ""

    linhas = []
    for (usuario, dia, equipe), g in sorted(grupos.items(), key=lambda x: (x[0][1], str(x[0][0])), reverse=True):
        total = sum(g["vol"].values())
        horas = (g["ultima"] - g["primeira"]).total_seconds() / 3600 if g["primeira"] else 0
        linhas.append([
            str(usuario), dia, equipe.nome if equipe else "sem equipe",
            g["vol"][Leitura.RECEBIMENTO], len(g["notas"][Leitura.RECEBIMENTO]),
            g["vol"][Leitura.STAGING],
            g["vol"][Leitura.CARREGAMENTO], len(g["notas"][Leitura.CARREGAMENTO]),
            len(g["ordens"]), media_min(g["ordens"]), len(g["cargas"]), media_min(g["cargas"]),
            round(total / max(horas, 0.25), 1) if total else 0,
        ])
    cab = ["Operador", "Dia do turno", "Equipe", "Vol. recebimento", "NF recebimento", "Vol. staging",
           "Vol. carregamento", "NF carregamento", "Ordens finalizadas", "Min. médio por ordem",
           "Cargas finalizadas", "Min. médio por carga", "Volumes por hora"]
    return cab, linhas


def parados(filial, de, ate):
    hoje = timezone.localdate()
    vols = Volume.objects.filter(nota__ciclo__filial=filial, status__in=Volume.NO_CD, nota__ciclo__prazo_saida__lt=hoje)
    linhas = []
    for g in vols.values("nota__ciclo__cliente__razao_social", "nota__rota__codigo", "nota__rota__nome") \
            .annotate(volumes=Count("id"), notas=Count("nota", distinct=True), prazo=Min("nota__ciclo__prazo_saida")) \
            .order_by("prazo"):
        rota = f"{g['nota__rota__codigo']} {g['nota__rota__nome']}" if g["nota__rota__codigo"] else "Sem rota"
        linhas.append([g["nota__ciclo__cliente__razao_social"], rota, g["notas"], g["volumes"], g["prazo"], (hoje - g["prazo"]).days])
    return ["Cliente", "Rota", "Notas", "Volumes", "Prazo mais antigo", "Dias de atraso"], linhas


def divergencias(filial, de, ate):
    inicio, fim = intervalo_datetime(de, ate)
    divs = Divergencia.objects.filter(ordem__filial=filial, criada_em__gte=inicio, criada_em__lt=fim)
    dados = defaultdict(lambda: defaultdict(int))
    for d in divs.values("ordem__ciclo__cliente__razao_social", "tipo", "status"):
        linha = dados[d["ordem__ciclo__cliente__razao_social"]]
        linha[d["tipo"]] += 1
        if d["status"] == Divergencia.ABERTA:
            linha["abertas"] += 1
    linhas = [[cliente, v[Divergencia.FALTA], v[Divergencia.SOBRA], v[Divergencia.AVARIA],
               v[Divergencia.FALTA] + v[Divergencia.SOBRA] + v[Divergencia.AVARIA], v["abertas"]]
              for cliente, v in sorted(dados.items())]
    return ["Cliente", "Faltas", "Sobras", "Avarias", "Total", "Ainda abertas"], linhas


def tempo_cd(filial, de, ate):
    inicio, fim = intervalo_datetime(de, ate)
    vols = Volume.objects.filter(nota__ciclo__filial=filial, expedido_em__gte=inicio, expedido_em__lt=fim,
                                 recebido_em__isnull=False).values("nota__ciclo__cliente__razao_social", "recebido_em", "expedido_em")
    dados = defaultdict(list)
    for v in vols:
        dados[v["nota__ciclo__cliente__razao_social"]].append((v["expedido_em"] - v["recebido_em"]).total_seconds() / 3600)
    linhas = [[cliente, len(h), round(sum(h) / len(h), 1), round(max(h), 1)] for cliente, h in sorted(dados.items())]
    return ["Cliente", "Volumes expedidos", "Horas no CD (média)", "Horas no CD (máximo)"], linhas


FUNCOES = {
    "entradas-saidas": entradas_saidas,
    "produtividade": produtividade,
    "parados": parados,
    "divergencias": divergencias,
    "tempo-cd": tempo_cd,
}


@supervisor
def relatorio(request, nome="produtividade"):
    if nome not in FUNCOES:
        nome = "produtividade"
    de, ate = periodo(request, 7)
    cabecalho, linhas = FUNCOES[nome](request.filial, de, ate)
    if request.GET.get("excel"):
        return excel(nome, cabecalho, linhas)
    return render(request, "operacao/relatorios.html", {
        "nome": nome, "titulo": RELATORIOS[nome], "relatorios": RELATORIOS,
        "cabecalho": cabecalho, "linhas": linhas, "de": de, "ate": ate,
    })
