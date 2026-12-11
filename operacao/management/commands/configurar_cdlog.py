"""Configuração inicial: filial, as 4 equipes de turno, docas e o primeiro supervisor.

Uso: python manage.py configurar_cdlog --filial "CD Log Biguaçu" --docas 8 --login admin --senha ********
"""
from datetime import time

from django.core.management.base import BaseCommand

from operacao.models import Doca, Equipe, Filial, Usuario

EQUIPES = [
    ("1º turno", time(7), time(16), "01234"),   # seg a sex
    ("2º turno", time(13), time(22), "01234"),  # seg a sex
    ("3º turno", time(22), time(7), "60123"),   # dom a qui, entra à noite
    ("4º turno", time(7), time(16), "12345"),   # ter a sáb
]


class Command(BaseCommand):
    help = "Cria a filial, as 4 equipes de turno da CDLog, as docas e um supervisor."

    def add_arguments(self, parser):
        parser.add_argument("--filial", default="CD Log Biguaçu")
        parser.add_argument("--cnpj", default="")
        parser.add_argument("--docas", type=int, default=8)
        parser.add_argument("--login", default="")
        parser.add_argument("--senha", default="")
        parser.add_argument("--nome", default="Supervisor")

    def handle(self, *args, **o):
        filial, _ = Filial.objects.get_or_create(nome=o["filial"], defaults={"cnpj": o["cnpj"]})
        for nome, inicio, fim, dias in EQUIPES:
            Equipe.objects.get_or_create(filial=filial, nome=nome, defaults={"inicio": inicio, "fim": fim, "dias": dias})
        for i in range(1, o["docas"] + 1):
            Doca.objects.get_or_create(filial=filial, codigo=f"D{i:02d}")
        if o["login"]:
            usuario, novo = Usuario.objects.get_or_create(username=o["login"], defaults={
                "nome": o["nome"], "perfil": Usuario.SUPERVISOR, "filial": filial, "is_staff": True, "is_superuser": True})
            if o["senha"]:
                usuario.set_password(o["senha"])
                usuario.save()
            self.stdout.write(f"Supervisor {'criado' if novo else 'já existia'}: {usuario.username}")
        self.stdout.write(self.style.SUCCESS(f"Filial {filial} pronta com {filial.equipes.count()} equipes e {filial.docas.count()} docas."))
