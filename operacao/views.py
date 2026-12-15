"""Telas do sistema web (Supervisor)."""
from decimal import Decimal

from django.contrib import messages
from django.db.models import Count, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from django import forms

from . import controle, paletes, servicos
from .models import (
    STAGING_PENDENCIAS,
    Carga,
    Ciclo,
    Divergencia,
    Doca,
    Evento,
    Leitura,
    Motorista,
    NotaFiscal,
    OrdemRecebimento,
    Rota,
    Veiculo,
    Volume,
)
from .servicos import ErroOperacao
from .util import excel, intervalo_datetime, periodo, supervisor


def inicio(request):
    if not request.user.is_authenticated:
        return redirect("login")
    if request.user.is_supervisor:
        return redirect("painel")
    return redirect("coletor")


# ------------------------------------------------------------------ painel


@supervisor
def painel(request):
    filial = request.filial
    hoje = timezone.localdate()
    docas = []
    for doca in Doca.objects.filter(filial=filial):
        docas.append({"doca": doca, "ocupacao": doca.ocupacao()})
    no_cd = Volume.objects.filter(nota__ciclo__filial=filial, status__in=Volume.NO_CD)
    vencidos = no_cd.filter(nota__ciclo__prazo_saida__lt=hoje)

    stagings = []
    for rota in Rota.objects.filter(filial=filial):
        vols = no_cd.filter(staging=rota.staging)
        stagings.append({
            "rota": rota,
            "volumes": vols.count(),
            "notas": vols.values("nota").distinct().count(),
            "peso": vols.values("nota").distinct().aggregate(p=Sum("nota__peso_kg"))["p"] or 0,
            "vencidos": vols.filter(nota__ciclo__prazo_saida__lt=hoje).count(),
        })
    pend = no_cd.filter(staging=STAGING_PENDENCIAS)
    aguardando_staging = no_cd.filter(status=Volume.RECEBIDO, staging="")
    contexto = {
        "docas": docas,
        "docas_livres": sum(1 for d in docas if not d["ocupacao"]),
        "ordens_conf": OrdemRecebimento.objects.filter(filial=filial, status=OrdemRecebimento.EM_CONFERENCIA),
        "cargas_car": Carga.objects.filter(filial=filial, status=Carga.EM_CARREGAMENTO),
        "volumes_cd": no_cd.count(),
        "notas_cd": no_cd.values("nota").distinct().count(),
        "vencidos": vencidos.count(),
        "stagings": stagings,
        "pendencias": pend.count(),
        "aguardando_staging": aguardando_staging.count(),
        "agora": timezone.localtime(),
    }
    return render(request, "operacao/painel.html", contexto)


# ------------------------------------------------------------------ importar NF-e


@supervisor
def importar(request):
    filial = request.filial
    if request.method == "POST":
        arquivos = []
        for arquivo in request.FILES.getlist("xmls"):
            if arquivo.name.lower().endswith(".zip"):
                import zipfile

                with zipfile.ZipFile(arquivo) as pacote:
                    for nome in pacote.namelist():
                        if nome.lower().endswith(".xml"):
                            arquivos.append((nome, pacote.read(nome)))
            else:
                arquivos.append((arquivo.name, arquivo.read()))
        if not arquivos:
            messages.error(request, "Escolha ao menos um arquivo XML (ou um .zip com XML).")
            return redirect("importar")
        res = servicos.importar_xmls(filial, request.user, arquivos)
        if res.ciclos:
            messages.success(
                request,
                f"{res.notas} notas e {res.volumes} volumes importados em "
                f"{len(res.ciclos)} ciclo(s): {', '.join(c.codigo for c in res.ciclos)}.",
            )
        for titulo, lista in [
            ("Clientes novos cadastrados com prazo padrão de 2 dias (confira em Cadastros)", res.clientes_novos),
            ("Notas sem rota para a cidade (cadastre a cidade na rota)", res.sem_rota),
            ("Notas sem código de caixa nos itens: serão bipadas pela chave da NF-e ou etiqueta CDLog", res.sem_codigo),
            ("Quantidade de caixas dos itens diferente dos volumes do transporte (vale a dos itens)", res.volumes_diferentes),
            ("Já importadas, ignoradas", res.duplicadas),
        ]:
            if lista:
                messages.warning(request, f"{titulo}: {', '.join(lista[:20])}{' ...' if len(lista) > 20 else ''}")
        for erro in res.erros[:20]:
            messages.error(request, erro)
        return redirect("importar")

    de, ate = periodo(request, 30)
    inicio, fim = intervalo_datetime(de, ate)
    ciclos = (
        Ciclo.objects.filter(filial=filial, importado_em__gte=inicio, importado_em__lt=fim)
        .select_related("cliente", "ordem")
        .annotate(n_notas=Count("notas", distinct=True), n_volumes=Sum("notas__qtd_volumes"), peso=Sum("notas__peso_kg"),
                  sem_rota=Count("notas", filter=Q(notas__rota__isnull=True), distinct=True))
    )
    if request.GET.get("excel"):
        return excel("ciclos", ["Ciclo", "Importado em", "Cliente", "Notas", "Volumes", "Peso (kg)", "Prazo de saída", "Ordem"],
                     [[c.codigo, c.importado_em, c.cliente.razao_social, c.n_notas, c.n_volumes, c.peso, c.prazo_saida,
                       getattr(getattr(c, "ordem", None), "codigo", "")] for c in ciclos])
    return render(request, "operacao/importar.html", {"ciclos": ciclos, "de": de, "ate": ate, "hoje": timezone.localdate()})


@supervisor
def ciclo_detalhe(request, pk):
    ciclo = get_object_or_404(Ciclo, pk=pk, filial=request.filial)
    if request.method == "POST":
        if "reatribuir" in request.POST:
            servicos.reatribuir_rotas(ciclo)
            messages.success(request, "Rotas recalculadas pela cidade do destinatário.")
        elif "nota" in request.POST:
            nota = get_object_or_404(NotaFiscal, pk=request.POST["nota"], ciclo=ciclo)
            nota.rota = Rota.objects.filter(pk=request.POST.get("rota") or 0, filial=request.filial).first()
            nota.save(update_fields=["rota"])
            messages.success(request, f"Rota da NF {nota.numero} alterada.")
        elif "prazo" in request.POST:
            ciclo.prazo_saida = request.POST["prazo"]
            ciclo.save(update_fields=["prazo_saida"])
            messages.success(request, "Prazo de saída alterado.")
        return redirect("ciclo", pk=ciclo.pk)
    notas = ciclo.notas.select_related("rota").annotate(
        recebidos=Count("volumes", filter=~Q(volumes__status__in=[Volume.ESPERADO, Volume.FALTA]))
    )
    return render(request, "operacao/ciclo.html", {"ciclo": ciclo, "notas": notas, "rotas": Rota.objects.filter(filial=request.filial)})


# ------------------------------------------------------------------ recebimentos


@supervisor
def recebimentos(request):
    filial = request.filial
    if request.method == "POST":
        ciclo = get_object_or_404(Ciclo, pk=request.POST.get("ciclo"), filial=filial)
        doca = get_object_or_404(Doca, pk=request.POST.get("doca"), filial=filial)
        placa, motorista = request.POST.get("placa", ""), request.POST.get("motorista", "")
        if not placa.strip() or not motorista.strip():
            messages.error(request, "Informe placa e motorista.")
            return redirect("recebimentos")
        try:
            ordem = servicos.registrar_chegada(ciclo, placa, motorista, doca, request.user)
        except ErroOperacao as erro:
            messages.error(request, str(erro))
            return redirect("recebimentos")
        messages.success(request, f"Ordem {ordem.codigo} criada na doca {doca.codigo}. Já aparece no coletor.")
        return redirect("ordem", pk=ordem.pk)

    de, ate = periodo(request, 7)
    inicio, fim = intervalo_datetime(de, ate)
    status = request.GET.get("status", "")
    ordens = OrdemRecebimento.objects.filter(filial=filial).select_related("ciclo__cliente", "doca")
    ordens = ordens.filter(Q(chegada__gte=inicio, chegada__lt=fim) | Q(status__in=OrdemRecebimento.ABERTAS))
    if status:
        ordens = ordens.filter(status=status)
    linhas = []
    for o in ordens:
        cont = servicos._contagem_ordem(o)
        linhas.append({"ordem": o, **cont})
    if request.GET.get("excel"):
        return excel("recebimentos", ["Ordem", "Ciclo", "Cliente", "Placa", "Motorista", "Doca", "Chegada", "Lidos", "Esperados", "Status"],
                     [[l["ordem"].codigo, l["ordem"].ciclo.codigo, l["ordem"].ciclo.cliente.razao_social, l["ordem"].placa,
                       l["ordem"].motorista, l["ordem"].doca.codigo, l["ordem"].chegada, l["lidos"], l["esperados"],
                       l["ordem"].get_status_display()] for l in linhas])
    ocupadas = [d.pk for d in Doca.objects.filter(filial=filial) if d.ocupacao()]
    contexto = {
        "linhas": linhas, "de": de, "ate": ate, "status": status, "status_opcoes": OrdemRecebimento.STATUS,
        "ciclos_sem_ordem": Ciclo.objects.filter(filial=filial, ordem__isnull=True).select_related("cliente"),
        "docas_livres": Doca.objects.filter(filial=filial).exclude(pk__in=ocupadas),
    }
    return render(request, "operacao/recebimentos.html", contexto)


@supervisor
def ordem_detalhe(request, pk):
    ordem = get_object_or_404(OrdemRecebimento.objects.select_related("ciclo__cliente", "doca"), pk=pk, filial=request.filial)
    if request.method == "POST":
        acao = request.POST.get("acao")
        try:
            if acao == "resumo":
                ordem.placa = request.POST.get("placa", ordem.placa).upper()
                ordem.motorista = request.POST.get("motorista", ordem.motorista)
                ordem.lacre = request.POST.get("lacre", "")
                ordem.observacao = request.POST.get("observacao", "")
                ordem.save()
                messages.success(request, "Resumo salvo.")
            elif acao == "aceitar":
                servicos.aceitar_diferenca(ordem, request.user, request.POST.get("motivo", ""))
                messages.success(request, "Diferença aceita. Ordem concluída.")
            elif acao == "rebipar":
                servicos.pedir_nova_bipagem(ordem, request.user, request.POST.get("motivo", ""))
                messages.success(request, "Ordem voltou para conferência no coletor.")
            elif acao == "finalizar":
                r = servicos.finalizar_recebimento(ordem, request.user)
                messages.success(request, f"Conferência finalizada: {r['faltas']} faltas, {r['sobras']} sobras.")
            elif acao == "controle":
                form = ControleForm(request.POST, instance=ordem)
                if not form.is_valid():
                    for campo, erros in form.errors.items():
                        rotulo = f"{form.fields[campo].label}: " if campo in form.fields else ""
                        messages.error(request, f"{rotulo}{' '.join(erros)}")
                    return redirect(f"{request.path}?aba=controle")
                form.save()
                n = paletes.lancar_recebimento(ordem, request.user)
                messages.success(request, "Controle de recebimento salvo." + (f" Entrada de {n} palete(s) no estoque de paletes." if n else ""))
            elif acao == "email":
                destinos = controle.enviar_email(ordem, request.user)
                messages.success(request, f"Controle de recebimento enviado para {', '.join(destinos)}.")
            elif acao == "ssw":
                r = controle.enviar_ocorrencias_ssw(ordem, request.user)
                if r["erros"]:
                    messages.error(request, f"SSW: {r['enviadas']} ocorrência(s) enviada(s) e {r['erros']} com erro. Veja o motivo na tabela.")
                else:
                    messages.success(request, f"SSW: {r['enviadas']} ocorrência(s) enviada(s).")
        except ErroOperacao as erro:
            messages.error(request, str(erro))
        aba = request.POST.get("aba")
        return redirect(f"{request.path}?aba={aba}" if aba else request.path)
    if request.GET.get("pdf"):
        resposta = HttpResponse(controle.pdf_controle(ordem), content_type="application/pdf")
        resposta["Content-Disposition"] = f'inline; filename="controle-recebimento-{ordem.codigo}.pdf"'
        return resposta
    divs = ordem.divergencias.select_related("volume__nota").order_by("tipo", "codigo_lido")
    contexto = {
        "ordem": ordem,
        **servicos._contagem_ordem(ordem),
        "faltas": divs.filter(tipo=Divergencia.FALTA),
        "sobras": divs.filter(tipo=Divergencia.SOBRA),
        "avarias": divs.filter(tipo=Divergencia.AVARIA),
        "faltando_agora": ordem.volumes().filter(status=Volume.ESPERADO).select_related("nota")[:500],
        "notas": ordem.ciclo.notas.annotate(
            recebidos=Count("volumes", filter=~Q(volumes__status__in=[Volume.ESPERADO, Volume.FALTA]))
        ),
        "aba": request.GET.get("aba", "resumo"),
    }
    if contexto["aba"] == "controle":
        contexto.update({"c": controle.dados_controle(ordem), "form": ControleForm(instance=ordem)})
    if request.GET.get("imprimir"):
        return render(request, "operacao/ordem_impressao.html", contexto)
    return render(request, "operacao/ordem.html", contexto)


class ControleForm(forms.ModelForm):
    """Campos do Controle de Recebimento que o supervisor completa ou corrige."""

    class Meta:
        model = OrdemRecebimento
        fields = ["chegada", "inicio_descarga", "fim_descarga", "saida", "motorista", "transportadora", "tipo_veiculo",
                  "placa", "placa_carreta", "transporte", "cubagem_m3", "lacre", "paletes_pbr", "paletes_chep",
                  "paletes_descartaveis", "paletes_quebrados", "tipo_carga", "lancado_kpi"]
        widgets = {
            "chegada": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
            "inicio_descarga": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
            "fim_descarga": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
            "saida": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "tipo_carga": forms.RadioSelect,
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for nome, campo in self.fields.items():
            if not isinstance(campo.widget, (forms.CheckboxInput, forms.RadioSelect)):
                campo.widget.attrs["class"] = "in"
        self.fields["placa"].label = "Placa"
        self.fields["tipo_carga"].required = True
        self.fields["tipo_carga"].choices = OrdemRecebimento.TIPOS_CARGA
        self.fields["tipo_carga"].error_messages["required"] = "Marque se a carga é paletizada ou batida."
        self.fields["cubagem_m3"].localize = True  # aceita 32,5
        self.fields["cubagem_m3"].widget = forms.TextInput(attrs={"class": "in", "inputmode": "decimal"})
        self.fields["cubagem_m3"].widget.is_localized = True
        if not self.instance.transportadora:
            self.initial["transportadora"] = controle.dados_controle(self.instance)["transportadora"] if self.instance.pk else ""

    PALETES = ["paletes_pbr", "paletes_chep", "paletes_descartaveis", "paletes_quebrados"]

    def clean(self):
        dados = super().clean()
        if dados.get("tipo_carga") == OrdemRecebimento.PALETIZADA:
            if not sum(dados.get(c) or 0 for c in self.PALETES):
                raise forms.ValidationError("Carga paletizada: informe a quantidade de paletes (PBR, CHEP, descartável ou quebrados).")
        elif dados.get("tipo_carga") == OrdemRecebimento.BATIDA:
            for c in self.PALETES:  # carga batida não tem palete
                dados[c] = 0
        return dados

    def clean_placa(self):
        return self.cleaned_data["placa"].upper().replace("-", "").strip()

    def clean_placa_carreta(self):
        return self.cleaned_data["placa_carreta"].upper().replace("-", "").strip()


# ------------------------------------------------------------------ cargas


@supervisor
def cargas(request):
    filial = request.filial
    if request.method == "POST":
        try:
            carga = servicos.criar_carga(
                filial,
                get_object_or_404(Rota, pk=request.POST.get("rota"), filial=filial),
                get_object_or_404(Veiculo, pk=request.POST.get("veiculo")),
                get_object_or_404(Motorista, pk=request.POST.get("motorista")),
                get_object_or_404(Doca, pk=request.POST.get("doca"), filial=filial),
                request.user,
            )
        except ErroOperacao as erro:
            messages.error(request, str(erro))
            return redirect("cargas")
        return redirect("carga", pk=carga.pk)
    de, ate = periodo(request, 7)
    inicio, fim = intervalo_datetime(de, ate)
    status = request.GET.get("status", "")
    lista = Carga.objects.filter(filial=filial).filter(
        Q(criada_em__gte=inicio, criada_em__lt=fim) | ~Q(status=Carga.EXPEDIDA)
    ).select_related("rota", "veiculo", "motorista", "doca").annotate(
        n_notas=Count("notas", distinct=True), n_vol=Sum("notas__qtd_volumes"), peso=Sum("notas__peso_kg")
    )
    if status:
        lista = lista.filter(status=status)
    if request.GET.get("excel"):
        return excel("cargas", ["Carga", "Rota", "Placa", "Motorista", "Doca", "Notas", "Volumes", "Peso (kg)", "Status", "Lacre", "Expedida em"],
                     [[c.codigo, str(c.rota), c.veiculo.placa, c.motorista.nome, c.doca.codigo, c.n_notas, c.n_vol, c.peso,
                       c.get_status_display(), c.lacre, c.expedida_em] for c in lista])
    ocupadas = [d.pk for d in Doca.objects.filter(filial=filial) if d.ocupacao()]
    contexto = {
        "cargas": lista, "de": de, "ate": ate, "status": status, "status_opcoes": Carga.STATUS,
        "rotas": Rota.objects.filter(filial=filial), "veiculos": Veiculo.objects.all(), "motoristas": Motorista.objects.all(),
        "docas_livres": Doca.objects.filter(filial=filial).exclude(pk__in=ocupadas),
    }
    return render(request, "operacao/cargas.html", contexto)


@supervisor
def carga_detalhe(request, pk):
    carga = get_object_or_404(Carga.objects.select_related("rota", "veiculo", "motorista", "doca"), pk=pk, filial=request.filial)
    if request.method == "POST":
        acao = request.POST.get("acao")
        try:
            if acao == "notas":
                servicos.definir_notas(carga, [int(i) for i in request.POST.getlist("notas")])
                messages.success(request, "Notas da carga salvas.")
            elif acao == "liberar":
                servicos.definir_notas(carga, [int(i) for i in request.POST.getlist("notas")])
                servicos.liberar_carga(carga, request.user)
                messages.success(request, "Carga liberada. Já aparece no coletor.")
            elif acao == "montagem":
                servicos.voltar_para_montagem(carga, request.user)
            elif acao == "fechar":
                servicos.fechar_carga(carga, request.POST.get("lacre", ""), request.user)
                messages.success(request, "Carga expedida. Imprima o romaneio e gere o arquivo do SSW.")
        except ErroOperacao as erro:
            messages.error(request, str(erro))
        return redirect("carga", pk=carga.pk)

    notas_carga = carga.notas.select_related("ciclo__cliente").annotate(
        carregados=Count("volumes", filter=Q(volumes__status__in=[Volume.CARREGADO, Volume.EXPEDIDO]))
    )
    disponiveis = servicos.notas_disponiveis(carga.rota) if carga.status == Carga.EM_MONTAGEM else []
    totais = carga.notas.aggregate(vol=Sum("qtd_volumes"), peso=Sum("peso_kg"), valor=Sum("valor"))
    peso = totais["peso"] or Decimal("0")
    capacidade = carga.veiculo.capacidade_kg or 0
    contexto = {
        "carga": carga,
        "notas_carga": notas_carga,
        "disponiveis": disponiveis,
        "totais": totais,
        "ocupacao": round(float(peso) / capacidade * 100) if capacidade else None,
        "contagem": servicos._contagem_carga(carga),
        "hoje": timezone.localdate(),
        "eventos": carga.eventos.select_related("usuario", "supervisor")[:50],
    }
    return render(request, "operacao/carga.html", contexto)


@supervisor
def romaneio(request, pk):
    carga = get_object_or_404(Carga.objects.select_related("rota", "veiculo", "motorista", "doca"), pk=pk, filial=request.filial)
    notas = carga.notas.select_related("ciclo__cliente").order_by("destinatario", "numero")
    totais = carga.notas.aggregate(vol=Sum("qtd_volumes"), peso=Sum("peso_kg"), valor=Sum("valor"))
    return render(request, "operacao/romaneio.html", {"carga": carga, "notas": notas, "totais": totais, "agora": timezone.localtime()})


@supervisor
def separacao(request, pk):
    """Mapa de separação: onde está cada produto que falta carregar, na ordem dos endereços."""
    carga = get_object_or_404(Carga.objects.select_related("rota", "veiculo", "motorista", "doca"), pk=pk, filial=request.filial)
    return render(request, "operacao/separacao.html", {"carga": carga, "linhas": servicos.roteiro_separacao(carga),
                                                       "agora": timezone.localtime()})


@supervisor
def arquivo_ssw(request, pk):
    from .ssw import arquivo_carga

    carga = get_object_or_404(Carga, pk=pk, filial=request.filial)
    nome, conteudo, tipo = arquivo_carga(carga)
    resposta = HttpResponse(conteudo, content_type=tipo)
    resposta["Content-Disposition"] = f'attachment; filename="{nome}"'
    return resposta


# ------------------------------------------------------------------ pendências


@supervisor
def pendencias(request):
    filial = request.filial
    if request.method == "POST":
        div = get_object_or_404(Divergencia, pk=request.POST.get("div"))
        try:
            servicos.resolver_pendencia(div, request.POST.get("acao"), request.user, request.POST.get("motivo", ""))
            messages.success(request, "Pendência resolvida.")
        except ErroOperacao as erro:
            messages.error(request, str(erro))
        return redirect(request.get_full_path())
    status = request.GET.get("status", Divergencia.ABERTA)
    tipo = request.GET.get("tipo", "")
    divs = Divergencia.objects.filter(Q(ordem__filial=filial) | Q(volume__nota__ciclo__filial=filial)).select_related(
        "ordem__ciclo__cliente", "volume__nota", "criada_por", "resolvida_por"
    ).distinct()
    if status:
        divs = divs.filter(status=status)
    if tipo:
        divs = divs.filter(tipo=tipo)
    if request.GET.get("excel"):
        return excel("pendencias", ["Tipo", "Status", "Ordem", "Cliente", "NF", "Volume / código", "Criada em", "Por", "Resolvida por", "Motivo"],
                     [[d.get_tipo_display(), d.get_status_display(), d.ordem.codigo if d.ordem else "",
                       d.ordem.ciclo.cliente.razao_social if d.ordem else "", d.volume.nota.numero if d.volume else "",
                       d.codigo_lido, d.criada_em, str(d.criada_por), str(d.resolvida_por or ""), d.motivo] for d in divs])
    return render(request, "operacao/pendencias.html", {
        "divs": divs[:500], "status": status, "tipo": tipo,
        "status_opcoes": Divergencia.STATUS, "tipo_opcoes": Divergencia.TIPOS,
    })


# ------------------------------------------------------------------ rastrear


@supervisor
def rastrear(request):
    termo = request.GET.get("q", "").strip()
    contexto = {"q": termo}
    local = servicos.staging_valido(termo, request.filial) if termo else None
    if local:
        contexto.update({"local": local, "conteudo": Volume.objects.filter(
            nota__ciclo__filial=request.filial, staging=local, status__in=Volume.NO_CD
        ).select_related("nota__ciclo__cliente", "nota__rota", "nota__carga").order_by("nota__numero", "sequencia")})
    elif termo:
        filial = request.filial
        vols = Volume.objects.filter(nota__ciclo__filial=filial).select_related("nota__ciclo__cliente", "nota__rota", "nota__carga")
        achado = servicos.CHAVE_RE.search(termo)
        nota = None
        volume = vols.filter(codigo=termo).first()
        if volume is None and not achado:
            volume = servicos.por_codigo_caixa(vols, termo).first()
        if volume:
            nota = volume.nota
        elif achado:
            nota = NotaFiscal.objects.filter(chave=achado.group(), ciclo__filial=filial).first()
        else:
            nota = NotaFiscal.objects.filter(numero=termo.lstrip("0") or termo, ciclo__filial=filial).first() or \
                NotaFiscal.objects.filter(numero=termo, ciclo__filial=filial).first()
        if nota:
            alvo = [volume] if volume else list(nota.volumes.all())
            linha = []
            for lei in Leitura.objects.filter(volume__in=alvo).select_related("usuario", "volume", "ordem", "carga"):
                linha.append({"quando": lei.lido_em, "o_que": f"{lei.get_etapa_display()} · {lei.get_resultado_display()}",
                              "onde": lei.staging or (lei.ordem.codigo if lei.ordem else "") or (lei.carga.codigo if lei.carga else ""),
                              "volume": lei.volume.sequencia if lei.volume else "", "quem": str(lei.usuario), "obs": lei.mensagem})
            filtro = Q(nota=nota) | Q(volume__in=alvo) | Q(ordem__ciclo=nota.ciclo)
            if nota.carga_id:
                filtro |= Q(carga_id=nota.carga_id)
            for ev in Evento.objects.filter(filtro).select_related("usuario", "supervisor"):
                linha.append({"quando": ev.criado_em, "o_que": ev.descricao, "onde": "", "volume": "",
                              "quem": f"{ev.usuario}" + (f" (autorizado por {ev.supervisor})" if ev.supervisor and ev.supervisor != ev.usuario else ""),
                              "obs": ev.motivo})
            linha.append({"quando": nota.ciclo.importado_em, "o_que": f"NF-e importada no ciclo {nota.ciclo.codigo}", "onde": "",
                          "volume": "", "quem": str(nota.ciclo.importado_por), "obs": ""})
            linha.sort(key=lambda x: x["quando"], reverse=True)
            contexto.update({"nota": nota, "volume": volume, "volumes": nota.volumes.all(), "linha": linha})
        else:
            contexto["nada"] = True
    return render(request, "operacao/rastrear.html", contexto)
