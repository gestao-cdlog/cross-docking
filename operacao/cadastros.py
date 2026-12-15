"""Os sete cadastros básicos, numa tela só, com um formulário genérico."""
from django import forms
from django.contrib import messages
from django.db.models import ProtectedError
from django.forms import modelform_factory
from django.shortcuts import get_object_or_404, redirect, render

from .models import Cliente, Doca, Equipe, Filial, Motorista, Rota, Transportadora, Usuario, Veiculo
from .util import supervisor


class UsuarioForm(forms.ModelForm):
    senha = forms.CharField(label="Senha", required=False, widget=forms.PasswordInput,
                            help_text="Deixe em branco para manter a senha atual.")

    class Meta:
        model = Usuario
        fields = ["nome", "username", "perfil", "filial", "equipe", "is_active"]
        labels = {"username": "Login", "is_active": "Ativo"}
        help_texts = {"username": ""}

    def clean(self):
        dados = super().clean()
        if not self.instance.pk and not dados.get("senha"):
            self.add_error("senha", "Informe a senha do novo usuário.")
        return dados

    def save(self, commit=True):
        usuario = super().save(commit=False)
        if self.cleaned_data.get("senha"):
            usuario.set_password(self.cleaned_data["senha"])
        if commit:
            usuario.save()
        return usuario


def _equipe_dias(obj):
    return obj.dias_texto()


CADASTROS = {
    "filiais": {"titulo": "Filiais", "model": Filial, "campos": ["nome", "cnpj"],
                "colunas": [("Nome", "nome"), ("CNPJ", "cnpj")]},
    "equipes": {"titulo": "Equipes de turno", "model": Equipe, "campos": ["filial", "nome", "inicio", "fim", "dias"],
                "colunas": [("Equipe", "nome"), ("Início", "inicio"), ("Fim", "fim"), ("Dias", _equipe_dias)], "filial": True},
    "clientes": {"titulo": "Clientes", "model": Cliente, "campos": ["cnpj", "razao_social", "lead_time_dias", "emails_ocorrencia"],
                 "colunas": [("CNPJ", "cnpj"), ("Razão social", "razao_social"), ("Prazo de saída (dias)", "lead_time_dias"), ("E-mails de ocorrência", lambda c: ", ".join(c.lista_emails()) or "—")]},
    "transportadoras": {"titulo": "Transportadoras", "model": Transportadora, "campos": ["cnpj", "nome"],
                        "colunas": [("CNPJ", "cnpj"), ("Nome", "nome")]},
    "veiculos": {"titulo": "Veículos", "model": Veiculo, "campos": ["placa", "tipo", "capacidade_kg", "transportadora"],
                 "colunas": [("Placa", "placa"), ("Tipo", "tipo"), ("Capacidade (kg)", "capacidade_kg"), ("Transportadora", "transportadora")]},
    "motoristas": {"titulo": "Motoristas", "model": Motorista, "campos": ["nome", "cpf"],
                   "colunas": [("Nome", "nome"), ("CPF", "cpf")]},
    "docas": {"titulo": "Docas", "model": Doca, "campos": ["filial", "codigo", "impressora_ip"],
              "colunas": [("Doca", "codigo"), ("Impressora", "impressora_ip"), ("Situação", lambda d: "Ocupada" if d.ocupacao() else "Livre")],
              "filial": True},
    "rotas": {"titulo": "Rotas e staging", "model": Rota, "campos": ["filial", "codigo", "nome", "staging", "cidades"],
              "colunas": [("Rota", "codigo"), ("Nome", "nome"), ("Staging", "staging"),
                          ("Cidades", lambda r: ", ".join(c.title() for c in r.lista_cidades()[:8]) + (" ..." if len(r.lista_cidades()) > 8 else ""))],
              "filial": True},
    "usuarios": {"titulo": "Usuários", "model": Usuario, "form": UsuarioForm,
                 "colunas": [("Nome", "nome"), ("Login", "username"), ("Perfil", "get_perfil_display"), ("Equipe", "equipe"),
                             ("Ativo", lambda u: "Sim" if u.is_active else "Não")], "filial": True},
}


def _valor(obj, coluna):
    if callable(coluna):
        return coluna(obj)
    valor = getattr(obj, coluna)
    valor = valor() if callable(valor) else valor
    return "" if valor is None else valor


@supervisor
def cadastro(request, tipo="clientes", pk=None):
    cfg = CADASTROS.get(tipo) or CADASTROS["clientes"]
    model = cfg["model"]
    form_class = cfg.get("form") or modelform_factory(model, fields=cfg["campos"])
    qs = model.objects.all()
    if cfg.get("filial"):
        qs = qs.filter(filial=request.filial)
    objeto = get_object_or_404(qs, pk=pk) if pk else None

    if request.method == "POST" and request.POST.get("excluir") and objeto:
        try:
            objeto.delete()
            messages.success(request, "Excluído.")
        except ProtectedError:
            messages.error(request, "Não dá para excluir: o registro já foi usado na operação.")
        return redirect("cadastro", tipo=tipo)

    form = form_class(request.POST or None, instance=objeto, initial={"filial": request.filial})
    if "filial" in form.fields and not request.user.is_superuser:
        form.fields["filial"].queryset = Filial.objects.filter(pk=request.filial.pk)
    if "equipe" in form.fields:
        form.fields["equipe"].queryset = Equipe.objects.filter(filial=request.filial)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"{cfg['titulo']}: salvo.")
        return redirect("cadastro", tipo=tipo)

    linhas = [{"pk": o.pk, "valores": [_valor(o, c) for _, c in cfg["colunas"]]} for o in qs]
    return render(request, "operacao/cadastros.html", {
        "tipo": tipo, "cfg": cfg, "cadastros": CADASTROS, "form": form, "objeto": objeto,
        "colunas": [t for t, _ in cfg["colunas"]], "linhas": linhas,
    })
