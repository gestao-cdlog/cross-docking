from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from . import models


@admin.register(models.Usuario)
class UsuarioAdmin(UserAdmin):
    list_display = ["username", "nome", "perfil", "filial", "equipe", "is_active"]
    fieldsets = UserAdmin.fieldsets + (("Cross docking", {"fields": ["nome", "perfil", "filial", "equipe"]}),)


for m in [models.Filial, models.Equipe, models.Cliente, models.Transportadora, models.Veiculo, models.Motorista,
          models.Doca, models.Rota, models.Endereco, models.Ciclo, models.OrdemRecebimento, models.Carga, models.NotaFiscal, models.OcorrenciaSSW, models.MovimentoPalete]:
    admin.site.register(m)


@admin.register(models.Leitura)
class LeituraAdmin(admin.ModelAdmin):
    list_display = ["lido_em", "etapa", "resultado", "codigo_lido", "usuario", "dia_turno"]
    list_filter = ["etapa", "resultado"]

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(models.Evento)
class EventoAdmin(admin.ModelAdmin):
    list_display = ["criado_em", "tipo", "descricao", "usuario", "supervisor", "motivo"]

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
