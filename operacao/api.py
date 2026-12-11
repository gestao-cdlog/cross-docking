"""API JSON usada pelo app do coletor."""
import json
from datetime import datetime
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.contrib.staticfiles import finders
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from . import servicos
from .models import STAGING_PENDENCIAS, Carga, OrdemRecebimento, Volume
from .servicos import ErroOperacao
from .util import filial_atual


def api(view):
    @wraps(view)
    def interna(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({"erro": "Sessão expirada. Entre de novo."}, status=401)
        request.filial = filial_atual(request)
        if request.content_type == "application/json":
            try:
                request.dados = json.loads(request.body or "{}")
            except ValueError:
                return JsonResponse({"erro": "JSON inválido"}, status=400)
        else:
            request.dados = request.POST
        try:
            return view(request, *args, **kwargs)
        except ErroOperacao as erro:
            return JsonResponse({"erro": str(erro)}, status=422)

    return interna


def _lido_em(request):
    texto = request.dados.get("lido_em")
    if not texto:
        return None
    try:
        momento = datetime.fromisoformat(texto.replace("Z", "+00:00"))
    except ValueError:
        return None
    return momento if timezone.is_aware(momento) else timezone.make_aware(momento)


def _supervisor(request):
    return servicos.autenticar_supervisor(request.dados.get("login", ""), request.dados.get("senha", ""))


def service_worker(request):
    caminho = finders.find("coletor/sw.js")
    with open(caminho, encoding="utf-8") as arquivo:
        resposta = HttpResponse(arquivo.read(), content_type="application/javascript")
    resposta["Service-Worker-Allowed"] = "/"
    resposta["Cache-Control"] = "no-cache"
    return resposta


@login_required
def coletor(request):
    return render(request, "operacao/coletor.html", {"pendencias": STAGING_PENDENCIAS})


@api
@require_GET
def eu(request):
    u = request.user
    return JsonResponse({"nome": str(u), "perfil": u.get_perfil_display(), "equipe": u.equipe.nome if u.equipe else "",
                         "filial": str(request.filial or "")})


# ------------------------------------------------------------ recebimento


def _resumo_ordem(o):
    return {"id": o.id, "codigo": o.codigo, "doca": o.doca.codigo, "cliente": o.ciclo.cliente.razao_social,
            "placa": o.placa, "status": o.get_status_display(), **servicos._contagem_ordem(o)}


def _volumes_json(volumes):
    return [{"codigo": v.codigo, "ean": v.ean, "ean_trib": v.ean_trib, "produto": v.produto, "outros": v.outros_codigos.split(), "desc": v.descricao[:30],
             "chave": v.nota.chave, "nf": v.nota.numero,
             "seq": v.sequencia, "qtd": v.nota.qtd_volumes, "status": v.status,
             "rota": f"{v.nota.rota.codigo} {v.nota.rota.nome}" if v.nota.rota else "SEM ROTA",
             "staging": servicos.destino_staging(v), "local": v.staging} for v in volumes.select_related("nota__rota")]


@api
@require_GET
def ordens(request):
    qs = OrdemRecebimento.objects.filter(filial=request.filial, status__in=[OrdemRecebimento.AGUARDANDO, OrdemRecebimento.EM_CONFERENCIA]) \
        .select_related("doca", "ciclo__cliente").order_by("chegada")
    return JsonResponse({"ordens": [_resumo_ordem(o) for o in qs]})


@api
@require_GET
def ordem(request, pk):
    o = get_object_or_404(OrdemRecebimento, pk=pk, filial=request.filial)
    return JsonResponse({**_resumo_ordem(o), "volumes": _volumes_json(o.volumes())})


@api
@require_POST
def ordem_bipar(request, pk):
    o = get_object_or_404(OrdemRecebimento, pk=pk, filial=request.filial)
    return JsonResponse(servicos.bipar_recebimento(o, request.dados.get("codigo", ""), request.user, _lido_em(request)))


@api
@require_POST
def ordem_sem_etiqueta(request, pk):
    o = get_object_or_404(OrdemRecebimento, pk=pk, filial=request.filial)
    return JsonResponse(servicos.volume_sem_etiqueta(o, request.dados.get("codigo", ""), request.user, _lido_em(request)))


@api
@require_POST
def ordem_avaria(request, pk):
    o = get_object_or_404(OrdemRecebimento, pk=pk, filial=request.filial)
    return JsonResponse(servicos.registrar_avaria(o, request.dados.get("codigo", ""), request.user,
                                                  foto=request.FILES.get("foto"), observacao=request.dados.get("observacao", "")))


@api
@require_POST
def ordem_finalizar(request, pk):
    o = get_object_or_404(OrdemRecebimento, pk=pk, filial=request.filial)
    return JsonResponse(servicos.finalizar_recebimento(o, request.user))


# ------------------------------------------------------------ staging


@api
@require_POST
def staging_validar(request):
    codigo = servicos.staging_valido(request.dados.get("staging", ""), request.filial)
    if not codigo:
        raise ErroOperacao("Código de staging ou posição desconhecido.")
    no_staging = Volume.objects.filter(nota__ciclo__filial=request.filial, staging=codigo, status__in=Volume.NO_CD).count()
    tipo = "Posição" if servicos.endereco_de(codigo, request.filial) else "Staging"
    return JsonResponse({"staging": codigo, "tipo": tipo, "volumes": no_staging})


@api
@require_POST
def staging_bipar(request):
    return JsonResponse(servicos.bipar_staging(request.dados.get("staging", ""), request.dados.get("codigo", ""),
                                               request.user, _lido_em(request)))


# ------------------------------------------------------------ carregamento


def _resumo_carga(c):
    return {"id": c.id, "codigo": c.codigo, "doca": c.doca.codigo, "rota": f"{c.rota.codigo} {c.rota.nome}",
            "staging": c.rota.staging, "placa": c.veiculo.placa, "status": c.get_status_display(), **servicos._contagem_carga(c)}


@api
@require_GET
def cargas(request):
    qs = Carga.objects.filter(filial=request.filial, status__in=[Carga.LIBERADA, Carga.EM_CARREGAMENTO],
                              fim_carregamento__isnull=True).select_related("doca", "rota", "veiculo").order_by("liberada_em")
    return JsonResponse({"cargas": [_resumo_carga(c) for c in qs]})


@api
@require_GET
def carga(request, pk):
    c = get_object_or_404(Carga, pk=pk, filial=request.filial)
    vols = c.volumes().exclude(status=Volume.FALTA).order_by(*servicos.ORDEM_SEPARACAO)
    return JsonResponse({**_resumo_carga(c), "volumes": _volumes_json(vols)})


@api
@require_POST
def carga_bipar(request, pk):
    c = get_object_or_404(Carga, pk=pk, filial=request.filial)
    return JsonResponse(servicos.bipar_carregamento(c, request.dados.get("codigo", ""), request.user, _lido_em(request)))


@api
@require_POST
def carga_finalizar(request, pk):
    c = get_object_or_404(Carga, pk=pk, filial=request.filial)
    sup = _supervisor(request) if request.dados.get("login") else None
    return JsonResponse(servicos.finalizar_carregamento(c, request.user, sup, request.dados.get("motivo", "")))


# ------------------------------------------------------------ exceções e consulta


@api
@require_POST
def desfazer(request):
    sup = _supervisor(request)
    ordem = carga = None
    if request.dados.get("ordem"):
        ordem = get_object_or_404(OrdemRecebimento, pk=request.dados["ordem"], filial=request.filial)
    if request.dados.get("carga"):
        carga = get_object_or_404(Carga, pk=request.dados["carga"], filial=request.filial)
    vol = servicos.desfazer_bipagem(request.dados.get("codigo", ""), request.user, sup, request.dados.get("motivo", ""),
                                    ordem=ordem, carga=carga)
    return JsonResponse({"cor": "amarelo", "titulo": "Bipagem desfeita", "linha1": f"NF {vol.nota.numero} · vol {vol.sequencia}",
                         "linha2": f"Autorizado por {sup}"})


@api
@require_GET
def consulta(request):
    codigo = request.GET.get("codigo", "").strip()
    local = servicos.staging_valido(codigo, request.filial) if codigo else None
    if local:
        itens = list(servicos.conteudo_local(local, request.filial))
        return JsonResponse({"local": local, "caixas": sum(i["caixas"] for i in itens),
                             "itens": [{"desc": i["descricao"] or "sem descrição", "ean": i["ean"], "caixas": i["caixas"]} for i in itens[:20]]})
    vols = Volume.objects.filter(nota__ciclo__filial=request.filial).select_related("nota__rota", "nota__carga", "nota__ciclo__cliente")
    vol = servicos._localizar(codigo, vols, [Volume.RECEBIDO, Volume.EM_STAGING])
    if not vol:
        raise ErroOperacao("Volume não encontrado.")
    ultima = vol.leituras.select_related("usuario").first()
    return JsonResponse({
        "nf": vol.nota.numero, "seq": vol.sequencia, "qtd": vol.nota.qtd_volumes, "cliente": vol.nota.ciclo.cliente.razao_social,
        "destinatario": vol.nota.destinatario, "cidade": f"{vol.nota.cidade}/{vol.nota.uf}",
        "status": vol.get_status_display(), "staging": vol.staging or "—", "destino": servicos.destino_staging(vol),
        "rota": f"{vol.nota.rota.codigo} {vol.nota.rota.nome}" if vol.nota.rota else "SEM ROTA",
        "carga": vol.nota.carga.codigo if vol.nota.carga else "",
        "ultima": f"{ultima.get_etapa_display()} por {ultima.usuario} em {timezone.localtime(ultima.lido_em):%d/%m %H:%M}" if ultima else "",
    })

