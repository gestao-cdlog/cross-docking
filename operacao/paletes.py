"""Estoque de paletes: entrada automática pelo recebimento paletizado, saídas e ajustes na tela Paletes."""
from django import forms
from django.contrib import messages
from django.db import transaction
from django.db.models import Case, IntegerField, Q, Sum, When
from django.shortcuts import redirect, render
from django.utils import timezone

from .models import Cliente, MovimentoPalete, OrdemRecebimento
from .servicos import ErroOperacao
from .util import excel, intervalo_datetime, periodo, supervisor

_SINAL = Case(When(sentido=MovimentoPalete.ENTRADA, then="quantidade"), default=0, output_field=IntegerField()) - \
    Case(When(sentido=MovimentoPalete.SAIDA, then="quantidade"), default=0, output_field=IntegerField())


def lancar_recebimento(ordem, usuario):
    """Entrada dos paletes do Controle de Recebimento. Refaz a entrada se o controle for corrigido."""
    with transaction.atomic():
        ordem.movimentos_palete.all().delete()
        if ordem.tipo_carga != OrdemRecebimento.PALETIZADA:
            return 0
        n = 0
        for tipo, campo in MovimentoPalete.CAMPO_ORDEM.items():
            qtd = getattr(ordem, campo) or 0
            if qtd:
                MovimentoPalete.objects.create(
                    filial=ordem.filial, sentido=MovimentoPalete.ENTRADA, tipo=tipo, quantidade=qtd,
                    cliente=ordem.ciclo.cliente, ordem=ordem, motivo=f"Recebimento {ordem.codigo}",
                    documento=ordem.placa, data=ordem.fim_descarga or ordem.chegada, usuario=usuario,
                )
                n += qtd
        return n


def saldos(filial):
    """Saldo por tipo e por cliente × tipo."""
    movs = MovimentoPalete.objects.filter(filial=filial)
    por_tipo = {t: 0 for t, _ in MovimentoPalete.TIPOS}
    for linha in movs.values("tipo").annotate(saldo=Sum(_SINAL)):
        por_tipo[linha["tipo"]] = linha["saldo"] or 0
    clientes = {}
    for linha in movs.values("cliente", "cliente__razao_social", "tipo").annotate(saldo=Sum(_SINAL)):
        c = clientes.setdefault(linha["cliente"], {"cliente": linha["cliente__razao_social"] or "Sem cliente (CDLog)",
                                                   "saldos": {t: 0 for t, _ in MovimentoPalete.TIPOS}})
        c["saldos"][linha["tipo"]] = linha["saldo"] or 0
    linhas = []
    for c in clientes.values():
        c["lista"] = [c["saldos"][t] for t, _ in MovimentoPalete.TIPOS]
        c["total"] = sum(c["lista"])
        if any(c["lista"]):
            linhas.append(c)
    linhas.sort(key=lambda c: c["cliente"])
    return por_tipo, linhas


def registrar(filial, usuario, sentido, tipo, quantidade, cliente=None, motivo="", documento=""):
    if quantidade <= 0:
        raise ErroOperacao("Informe a quantidade.")
    if sentido == MovimentoPalete.SAIDA:
        saldo = MovimentoPalete.objects.filter(filial=filial, tipo=tipo).aggregate(s=Sum(_SINAL))["s"] or 0
        if quantidade > saldo:
            raise ErroOperacao(f"Saldo de {dict(MovimentoPalete.TIPOS)[tipo]} é {saldo}; não dá para dar saída de {quantidade}.")
    return MovimentoPalete.objects.create(filial=filial, usuario=usuario, sentido=sentido, tipo=tipo, quantidade=quantidade,
                                          cliente=cliente, motivo=motivo.strip()[:120], documento=documento.strip()[:60])


class MovimentoForm(forms.Form):
    sentido = forms.ChoiceField(label="Movimento", choices=MovimentoPalete.SENTIDOS, initial=MovimentoPalete.SAIDA)
    tipo = forms.ChoiceField(label="Palete", choices=MovimentoPalete.TIPOS)
    quantidade = forms.IntegerField(min_value=1)
    cliente = forms.ModelChoiceField(Cliente.objects.all(), required=False, empty_label="Sem cliente (CDLog)")
    motivo = forms.CharField(max_length=120, widget=forms.TextInput(attrs={"list": "motivos"}))
    documento = forms.CharField(max_length=60, required=False, help_text="Vale-palete, NF, placa...")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for campo in self.fields.values():
            campo.widget.attrs["class"] = "in"


MOTIVOS = ["Devolução ao cliente", "Troca com a transportadora", "Usado na expedição", "Descarte (quebrado)",
           "Ajuste de inventário", "Compra"]


@supervisor
def paletes(request):
    filial = request.filial
    form = MovimentoForm(request.POST or None)
    if request.method == "POST":
        if form.is_valid():
            d = form.cleaned_data
            try:
                registrar(filial, request.user, d["sentido"], d["tipo"], d["quantidade"], d["cliente"], d["motivo"], d["documento"])
                messages.success(request, f"{dict(MovimentoPalete.SENTIDOS)[d['sentido']]} de {d['quantidade']} "
                                          f"{dict(MovimentoPalete.TIPOS)[d['tipo']]} registrada.")
                return redirect("paletes")
            except ErroOperacao as erro:
                messages.error(request, str(erro))
        else:
            messages.error(request, "Confira os campos do movimento.")
    de, ate = periodo(request, 30)
    inicio, fim = intervalo_datetime(de, ate)
    movs = MovimentoPalete.objects.filter(filial=filial, data__gte=inicio, data__lt=fim).select_related("cliente", "ordem", "usuario")
    if request.GET.get("cliente"):
        movs = movs.filter(cliente_id=request.GET["cliente"])
    if request.GET.get("excel"):
        return excel("paletes", ["Data", "Movimento", "Palete", "Quantidade", "Cliente", "Motivo", "Documento", "Ordem", "Usuário"],
                     [[m.data, m.get_sentido_display(), m.get_tipo_display(), m.sinal, m.cliente.razao_social if m.cliente else "",
                       m.motivo, m.documento, m.ordem.codigo if m.ordem else "", str(m.usuario)] for m in movs])
    por_tipo, por_cliente = saldos(filial)
    totais_periodo = movs.aggregate(entradas=Sum("quantidade", filter=Q(sentido=MovimentoPalete.ENTRADA)),
                                    saidas=Sum("quantidade", filter=Q(sentido=MovimentoPalete.SAIDA)))
    return render(request, "operacao/paletes.html", {
        "form": form, "movs": movs[:500], "de": de, "ate": ate, "motivos": MOTIVOS,
        "por_tipo": [(nome, por_tipo[t]) for t, nome in MovimentoPalete.TIPOS], "total": sum(por_tipo.values()),
        "por_cliente": por_cliente, "tipos": [nome for _, nome in MovimentoPalete.TIPOS],
        "clientes": Cliente.objects.filter(movimentos_palete__filial=filial).distinct(), "cliente": request.GET.get("cliente", ""),
        "periodo": totais_periodo, "agora": timezone.localtime(),
    })
