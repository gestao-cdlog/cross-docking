"""Base de demonstração para treinar a equipe (não use em produção)."""
from django.core.management import call_command
from django.core.management.base import BaseCommand

from operacao import servicos
from operacao.amostras import xml_nfe
from operacao.models import Cliente, Equipe, Filial, Motorista, Rota, Usuario, Veiculo

ROTAS = [
    ("R01", "Florianópolis", "STG-R01", "Florianópolis\nSão José"),
    ("R02", "Grande Floripa", "STG-R02", "Palhoça\nBiguaçu\nSanto Amaro da Imperatriz"),
    ("R03", "Vale do Itajaí", "STG-R03", "Blumenau\nBrusque\nGaspar"),
    ("R04", "Itajaí e litoral", "STG-R04", "Itajaí\nBalneário Camboriú\nNavegantes"),
]


class Command(BaseCommand):
    help = "Cria rotas, clientes, veículos, usuários de exemplo e importa NF-e fictícias."

    def handle(self, *args, **o):
        call_command("configurar_cdlog", login="supervisor", senha="cdlog123", nome="Supervisor Demo")
        filial = Filial.objects.get(nome="CD Log Biguaçu")
        for codigo, nome, stg, cidades in ROTAS:
            Rota.objects.get_or_create(filial=filial, codigo=codigo, defaults={"nome": nome, "staging": stg, "cidades": cidades})
        Cliente.objects.get_or_create(cnpj="11222333000181", defaults={"razao_social": "Bella Cosméticos Ltda", "lead_time_dias": 2})
        Cliente.objects.get_or_create(cnpj="44555666000199", defaults={"razao_social": "NutriMax Alimentos", "lead_time_dias": 1})
        Veiculo.objects.get_or_create(placa="MCU3J32", defaults={"tipo": "Truck", "capacidade_kg": 12000})
        Veiculo.objects.get_or_create(placa="QHT7C90", defaults={"tipo": "VUC", "capacidade_kg": 3500})
        Motorista.objects.get_or_create(nome="João Pereira", defaults={"cpf": "000.000.000-00"})
        for i, equipe in enumerate(Equipe.objects.filter(filial=filial), start=1):
            op, novo = Usuario.objects.get_or_create(username=f"operador{i}", defaults={
                "nome": f"Operador {i}", "perfil": Usuario.OPERADOR, "filial": filial, "equipe": equipe})
            if novo:
                op.set_password("cdlog123")
                op.save()
        sup = Usuario.objects.get(username="supervisor")
        cidades = ["Florianópolis", "São José", "Palhoça", "Blumenau", "Itajaí", "Biguaçu", "Lages"]
        arquivos = [(f"nf{n}.xml", xml_nfe(n, cidade=cidades[n % len(cidades)], volumes=1 + n % 4, destinatario=f"Cliente final {n}"))
                    for n in range(1001, 1013)]
        arquivos += [(f"nf{n}.xml", xml_nfe(n, emitente="NutriMax Alimentos", cnpj_emit="44555666000199",
                                            cidade=cidades[n % 5], volumes=2, destinatario=f"Mercado {n}")) for n in range(5001, 5006)]
        res = servicos.importar_xmls(filial, sup, arquivos)
        self.stdout.write(self.style.SUCCESS(
            f"Demo pronta: {res.notas} notas, {res.volumes} volumes. Logins: supervisor / operador1..4, senha cdlog123."))
