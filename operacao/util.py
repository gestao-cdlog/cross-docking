from datetime import date, datetime, timedelta
from functools import wraps
from io import BytesIO

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import redirect
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Font

from .models import Filial


def filial_atual(request):
    if request.user.filial_id:
        return request.user.filial
    return Filial.objects.first()


def supervisor(view):
    """Telas do web: só Supervisor. Operador vai para o coletor."""

    @login_required
    @wraps(view)
    def interna(request, *args, **kwargs):
        if not request.user.is_supervisor:
            return redirect("coletor")
        request.filial = filial_atual(request)
        if request.filial is None:
            return redirect("/admin/operacao/filial/add/")
        return view(request, *args, **kwargs)

    return interna


def periodo(request, dias_padrao=7):
    """Lê ?de=AAAA-MM-DD&ate=AAAA-MM-DD; padrão: últimos `dias_padrao` dias."""
    hoje = timezone.localdate()

    def ler(nome, padrao):
        try:
            return date.fromisoformat(request.GET.get(nome, ""))
        except ValueError:
            return padrao

    de = ler("de", hoje - timedelta(days=dias_padrao - 1))
    ate = ler("ate", hoje)
    return de, ate


def intervalo_datetime(de, ate):
    tz = timezone.get_current_timezone()
    inicio = datetime.combine(de, datetime.min.time(), tzinfo=tz)
    fim = datetime.combine(ate + timedelta(days=1), datetime.min.time(), tzinfo=tz)
    return inicio, fim


def excel(nome_arquivo, cabecalho, linhas):
    wb = Workbook()
    ws = wb.active
    ws.title = nome_arquivo[:30]
    ws.append(cabecalho)
    for celula in ws[1]:
        celula.font = Font(bold=True)
    for linha in linhas:
        ws.append([
            timezone.localtime(v).replace(tzinfo=None) if isinstance(v, datetime) and timezone.is_aware(v) else v
            for v in linha
        ])
    for coluna in ws.columns:
        largura = max(len(str(c.value or "")) for c in coluna)
        ws.column_dimensions[coluna[0].column_letter].width = min(max(10, largura + 2), 60)
    buffer = BytesIO()
    wb.save(buffer)
    resposta = HttpResponse(
        buffer.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resposta["Content-Disposition"] = f'attachment; filename="{nome_arquivo}.xlsx"'
    return resposta
