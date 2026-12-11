"""Endereços (posições palete): gerar o layout em lote, ver ocupação e imprimir etiquetas."""
from django.contrib import messages
from django.db.models import Count
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils.safestring import mark_safe

from . import servicos
from .codigo_barras import code128_svg
from .models import STAGING_PENDENCIAS, Doca, Endereco, Rota, Volume
from .util import excel, supervisor


def _faixa(request, nome, padrao=1):
    try:
        de = int(request.POST.get(f"{nome}_de") or padrao)
        ate = int(request.POST.get(f"{nome}_ate") or de)
    except ValueError:
        raise servicos.ErroOperacao("Use só números.")
    if de < 1 or ate < de or ate - de > 199:
        raise servicos.ErroOperacao(f"Faixa inválida em {nome}.")
    return range(de, ate + 1)


def _filtrados(request):
    qs = Endereco.objects.filter(filial=request.filial)
    if request.GET.get("rua"):
        qs = qs.filter(rua=request.GET["rua"])
    if request.GET.get("predio"):
        qs = qs.filter(predio=request.GET["predio"])
    return qs


@supervisor
def enderecos(request):
    if request.method == "POST":
        if request.POST.get("acao") == "ativo":
            e = Endereco.objects.filter(filial=request.filial, pk=request.POST.get("id")).first()
            if e:
                e.ativo = not e.ativo
                e.save(update_fields=["ativo"])
            return redirect(request.get_full_path())
        try:
            ruas, predios = _faixa(request, "rua"), _faixa(request, "predio")
            niveis, aptos = _faixa(request, "nivel"), _faixa(request, "apto")
            total = len(ruas) * len(predios) * len(niveis) * len(aptos)
            if total > 5000:
                raise servicos.ErroOperacao(f"São {total} posições de uma vez; gere por partes (até 5.000).")
            novos = servicos.gerar_enderecos(request.filial, ruas, predios, niveis, aptos)
            messages.success(request, f"{novos} posições novas criadas ({total - novos} já existiam).")
        except servicos.ErroOperacao as erro:
            messages.error(request, str(erro))
        return redirect("enderecos")

    ocupacao = dict(
        Volume.objects.filter(nota__ciclo__filial=request.filial, status__in=Volume.NO_CD)
        .exclude(staging="").values_list("staging").annotate(n=Count("id"))
    )
    qs = _filtrados(request)
    linhas = [{"e": e, "caixas": ocupacao.get(e.codigo, 0)} for e in qs]
    if request.GET.get("excel"):
        return excel("enderecos", ["Endereço", "Rua", "Prédio", "Nível", "Apartamento", "Ativo", "Caixas"],
                     [[l["e"].codigo, l["e"].rua, l["e"].predio, l["e"].nivel, l["e"].apartamento,
                       "Sim" if l["e"].ativo else "Não", l["caixas"]] for l in linhas])
    ocupadas = sum(1 for l in linhas if l["caixas"])
    return render(request, "operacao/enderecos.html", {
        "linhas": linhas[:2000], "total": len(linhas), "ocupadas": ocupadas,
        "ruas": Endereco.objects.filter(filial=request.filial).values_list("rua", flat=True).distinct().order_by("rua"),
        "docas": Doca.objects.filter(filial=request.filial).exclude(impressora_ip=""),
        "rua": request.GET.get("rua", ""), "predio": request.GET.get("predio", ""),
    })


@supervisor
def etiquetas(request):
    """Etiquetas das posições (ou dos stagings das rotas, com ?stagings=1).

    Sem formato: folha A4 para impressora comum (3 x 8 por página).
    ?formato=zpl: arquivo para Zebra, etiqueta 100 x 50 mm.
    POST com doca: envia o ZPL direto para a Zebra da doca (porta 9100).
    """
    if request.method == "POST":
        request.GET = request.POST
    if request.GET.get("stagings"):
        itens = [(r.staging, f"{r.codigo} {r.nome}") for r in Rota.objects.filter(filial=request.filial)]
        itens.append((STAGING_PENDENCIAS, "Avarias e volumes sem rota"))
    else:
        itens = [(e.codigo, f"Rua {e.rua:02d} · Prédio {e.predio:02d} · Nível {e.nivel} · Apto {e.apartamento}")
                 for e in _filtrados(request).filter(ativo=True)]
    if request.GET.get("formato") == "zpl":
        zpl = "".join(
            "^XA^CI28^PW800^LL400"
            f"^FO40,30^A0N,90,90^FD{codigo}^FS"
            f"^FO40,130^A0N,30,30^FD{legenda}^FS"
            f"^FO40,180^BY3^BCN,170,N,N,N^FD{codigo}^FS^XZ\n"
            for codigo, legenda in itens
        )
        if request.method == "POST":
            doca = Doca.objects.filter(filial=request.filial, pk=request.POST.get("doca")).first()
            if not itens:
                messages.error(request, "Nenhuma etiqueta para imprimir.")
            elif doca and servicos.enviar_zpl(doca.impressora_ip, zpl):
                messages.success(request, f"{len(itens)} etiquetas enviadas para a Zebra da {doca}.")
            else:
                messages.error(request, "Não consegui falar com a impressora. Confira o IP da Zebra no cadastro da doca.")
            return redirect("enderecos")
        resposta = HttpResponse(zpl, content_type="text/plain; charset=utf-8")
        resposta["Content-Disposition"] = 'attachment; filename="etiquetas-enderecos.zpl"'
        return resposta
    etiquetas_ = [{"codigo": c, "legenda": l, "barras": mark_safe(code128_svg(c, altura=70, modulo=2))} for c, l in itens]
    return render(request, "operacao/etiquetas.html", {"etiquetas": etiquetas_})


