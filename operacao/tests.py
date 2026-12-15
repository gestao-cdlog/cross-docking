from unittest import mock
from datetime import datetime, time, timedelta

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from . import controle, paletes, servicos
from .amostras import xml_nfe
from .models import (
    Carga, Divergencia, Doca, Equipe, Filial, Leitura, Motorista, NotaFiscal, OcorrenciaSSW, MovimentoPalete,
    OrdemRecebimento, Rota, Usuario, Veiculo, Volume,
)
from .nfe import ler_nfe
from .relatorios import produtividade
from .servicos import ErroOperacao


class Base(TestCase):
    def setUp(self):
        self.filial = Filial.objects.create(nome="CD Log Biguaçu")
        self.turno1 = Equipe.objects.create(filial=self.filial, nome="1º turno", inicio=time(7), fim=time(16), dias="01234")
        self.turno3 = Equipe.objects.create(filial=self.filial, nome="3º turno", inicio=time(22), fim=time(7), dias="60123")
        self.sup = Usuario.objects.create_user("sup", password="segredo1", perfil=Usuario.SUPERVISOR, filial=self.filial, nome="Sup")
        self.op = Usuario.objects.create_user("op", password="segredo1", perfil=Usuario.OPERADOR, filial=self.filial, equipe=self.turno1)
        self.rota = Rota.objects.create(filial=self.filial, codigo="R01", nome="Floripa", staging="STG-R01", cidades="Florianópolis\nSão José")
        self.doca = Doca.objects.create(filial=self.filial, codigo="D01")
        self.doca2 = Doca.objects.create(filial=self.filial, codigo="D02")
        self.veiculo = Veiculo.objects.create(placa="ABC1D23", capacidade_kg=1000)
        self.motorista = Motorista.objects.create(nome="João")

    def importar(self, *notas):
        arquivos = [(f"{n}.xml", xml_nfe(n, volumes=v, cidade=c)) for n, v, c in notas]
        return servicos.importar_xmls(self.filial, self.sup, arquivos)

    def receber_tudo(self, ordem):
        for vol in ordem.volumes():
            servicos.bipar_recebimento(ordem, vol.codigo, self.op)
        return servicos.finalizar_recebimento(ordem, self.op)


class NfeTest(Base):
    def test_le_xml(self):
        dados = ler_nfe(xml_nfe(123, volumes=4, cidade="São José", peso="10.5"))
        self.assertEqual(dados.numero, "123")
        self.assertEqual(dados.qtd_volumes, 4)
        self.assertEqual(dados.cidade, "São José")
        self.assertEqual(len(dados.chave), 44)

    def test_importa_cria_ciclo_volumes_e_rota(self):
        res = self.importar((1, 3, "Florianópolis"), (2, 2, "SAO JOSE"), (3, 1, "Lages"))
        self.assertEqual(len(res.ciclos), 1)
        self.assertEqual(res.volumes, 6)
        self.assertEqual(len(res.sem_rota), 1)
        self.assertEqual(NotaFiscal.objects.get(numero="2").rota, self.rota)
        ciclo = res.ciclos[0]
        self.assertEqual(ciclo.prazo_saida, timezone.localdate() + timedelta(days=ciclo.cliente.lead_time_dias))

    def test_nao_importa_duplicada(self):
        xml = xml_nfe(1)
        servicos.importar_xmls(self.filial, self.sup, [("a.xml", xml)])
        res = servicos.importar_xmls(self.filial, self.sup, [("a.xml", xml)])
        self.assertEqual(res.notas, 0)
        self.assertEqual(len(res.duplicadas), 1)


class FluxoTest(Base):
    def test_fluxo_completo_sem_divergencia(self):
        ciclo = self.importar((1, 2, "Florianópolis"), (2, 1, "Florianópolis")).ciclos[0]
        ordem = servicos.registrar_chegada(ciclo, "xyz-1a23", "Carlos", self.doca, self.sup)
        self.assertEqual(ordem.placa, "XYZ1A23")
        with self.assertRaises(ErroOperacao):  # doca ocupada
            servicos.criar_carga(self.filial, self.rota, self.veiculo, self.motorista, self.doca, self.sup)

        r = self.receber_tudo(ordem)
        self.assertEqual((r["faltas"], r["sobras"]), (0, 0))
        ordem.refresh_from_db()
        self.assertEqual(ordem.status, OrdemRecebimento.CONCLUIDA)
        self.assertIsNone(self.doca.ocupacao())

        for vol in ordem.volumes():
            self.assertEqual(servicos.bipar_staging("STG-R01", vol.codigo, self.op)["cor"], "verde")

        carga = servicos.criar_carga(self.filial, self.rota, self.veiculo, self.motorista, self.doca2, self.sup)
        disponiveis = servicos.notas_disponiveis(self.rota)
        self.assertEqual(disponiveis.count(), 2)
        servicos.definir_notas(carga, [n.pk for n in disponiveis])
        servicos.liberar_carga(carga, self.sup)
        for vol in carga.volumes():
            self.assertEqual(servicos.bipar_carregamento(carga, vol.codigo, self.op)["cor"], "verde")
        self.assertEqual(servicos.bipar_carregamento(carga, vol.codigo, self.op)["cor"], "amarelo")
        r = servicos.finalizar_carregamento(carga, self.op)
        self.assertFalse(r["precisa_autorizacao"])
        servicos.fechar_carga(carga, "L123", self.sup)
        carga.refresh_from_db()
        self.assertEqual(carga.status, Carga.EXPEDIDA)
        self.assertFalse(carga.volumes().exclude(status=Volume.EXPEDIDO).exists())

        from .ssw import arquivo_carga
        import io, zipfile
        nome, conteudo, _ = arquivo_carga(carga)
        nomes = zipfile.ZipFile(io.BytesIO(conteudo)).namelist()
        self.assertEqual(sorted(nomes), sorted(f"{n.chave}-nfe.xml" for n in carga.notas.all()))

    def test_bipar_pela_chave_conta_um_volume_por_leitura(self):
        ciclo = self.importar((1, 3, "Florianópolis")).ciclos[0]
        ordem = servicos.registrar_chegada(ciclo, "AAA1111", "X", self.doca, self.sup)
        chave = ciclo.notas.first().chave
        cores = [servicos.bipar_recebimento(ordem, chave, self.op)["cor"] for _ in range(4)]
        self.assertEqual(cores, ["verde", "verde", "verde", "amarelo"])

    def test_faltas_sobras_e_aceite(self):
        ciclo = self.importar((1, 3, "Florianópolis")).ciclos[0]
        ordem = servicos.registrar_chegada(ciclo, "AAA1111", "X", self.doca, self.sup)
        vols = list(ordem.volumes())
        servicos.bipar_recebimento(ordem, vols[0].codigo, self.op)
        self.assertEqual(servicos.bipar_recebimento(ordem, vols[0].codigo, self.op)["cor"], "amarelo")
        self.assertEqual(servicos.bipar_recebimento(ordem, "ETIQUETA-ESTRANHA", self.op)["cor"], "vermelho")
        r = servicos.finalizar_recebimento(ordem, self.op)
        self.assertEqual((r["faltas"], r["sobras"]), (2, 1))
        ordem.refresh_from_db()
        self.assertEqual(ordem.status, OrdemRecebimento.COM_DIVERGENCIA)
        self.assertEqual(servicos.notas_disponiveis(self.rota).count(), 0)

        servicos.pedir_nova_bipagem(ordem, self.sup)
        servicos.bipar_recebimento(ordem, vols[1].codigo, self.op)
        r = servicos.finalizar_recebimento(ordem, self.op)
        self.assertEqual(r["faltas"], 1)

        ordem.refresh_from_db()
        with self.assertRaises(ErroOperacao):
            servicos.aceitar_diferenca(ordem, self.sup, "")
        servicos.aceitar_diferenca(ordem, self.sup, "Falta no remetente")
        ordem.refresh_from_db()
        self.assertEqual(ordem.status, OrdemRecebimento.CONCLUIDA)
        self.assertEqual(Volume.objects.get(pk=vols[2].pk).status, Volume.FALTA)
        self.assertEqual(servicos.notas_disponiveis(self.rota).count(), 1)

    def test_avaria_vai_para_pendencias_e_bloqueia_staging_errado(self):
        ciclo = self.importar((1, 2, "Florianópolis")).ciclos[0]
        ordem = servicos.registrar_chegada(ciclo, "AAA1111", "X", self.doca, self.sup)
        v1, v2 = ordem.volumes()
        servicos.registrar_avaria(ordem, v1.codigo, self.op, observacao="caixa amassada")
        servicos.bipar_recebimento(ordem, v2.codigo, self.op)
        servicos.finalizar_recebimento(ordem, self.op)
        self.assertEqual(servicos.bipar_staging("STG-R01", v1.codigo, self.op)["titulo"], "Staging errado")
        self.assertEqual(servicos.bipar_staging("PENDENCIAS", v1.codigo, self.op)["cor"], "verde")
        self.assertEqual(servicos.notas_disponiveis(self.rota).count(), 0)
        div = Divergencia.objects.get(tipo=Divergencia.AVARIA)
        servicos.resolver_pendencia(div, "liberar", self.sup, "Cliente aceitou")
        self.assertEqual(servicos.bipar_staging("STG-R01", v1.codigo, self.op)["cor"], "verde")
        self.assertEqual(servicos.notas_disponiveis(self.rota).count(), 1)

    def test_saida_com_falta_exige_supervisor_e_tira_a_nota(self):
        ciclo = self.importar((1, 2, "Florianópolis"), (2, 1, "Florianópolis")).ciclos[0]
        ordem = servicos.registrar_chegada(ciclo, "AAA1111", "X", self.doca, self.sup)
        self.receber_tudo(ordem)
        carga = servicos.criar_carga(self.filial, self.rota, self.veiculo, self.motorista, self.doca2, self.sup)
        servicos.definir_notas(carga, [n.pk for n in servicos.notas_disponiveis(self.rota)])
        servicos.liberar_carga(carga, self.sup)
        nf1 = NotaFiscal.objects.get(numero="1")
        servicos.bipar_carregamento(carga, nf1.volumes.first().codigo, self.op)
        servicos.bipar_carregamento(carga, NotaFiscal.objects.get(numero="2").volumes.first().codigo, self.op)
        r = servicos.finalizar_carregamento(carga, self.op)
        self.assertTrue(r["precisa_autorizacao"])
        with self.assertRaises(ErroOperacao):
            servicos.autenticar_supervisor("op", "segredo1")
        sup = servicos.autenticar_supervisor("sup", "segredo1")
        r = servicos.finalizar_carregamento(carga, self.op, sup, "Volume não achado")
        self.assertEqual(r["retiradas"], 1)
        nf1.refresh_from_db()
        self.assertIsNone(nf1.carga)
        self.assertFalse(nf1.volumes.filter(status=Volume.CARREGADO).exists())
        self.assertEqual(carga.notas.count(), 1)

    def test_volume_de_outra_carga_e_vermelho(self):
        ciclo = self.importar((1, 1, "Florianópolis"), (2, 1, "Lages")).ciclos[0]
        ordem = servicos.registrar_chegada(ciclo, "AAA1111", "X", self.doca, self.sup)
        self.receber_tudo(ordem)
        carga = servicos.criar_carga(self.filial, self.rota, self.veiculo, self.motorista, self.doca2, self.sup)
        servicos.definir_notas(carga, [n.pk for n in servicos.notas_disponiveis(self.rota)])
        servicos.liberar_carga(carga, self.sup)
        fora = NotaFiscal.objects.get(numero="2").volumes.first()
        self.assertEqual(servicos.bipar_carregamento(carga, fora.codigo, self.op)["cor"], "vermelho")


class CodigoCaixaTest(Base):
    def setUp(self):
        super().setUp()
        self.rota3 = Rota.objects.create(filial=self.filial, codigo="R03", nome="Vale", staging="STG-R03", cidades="Blumenau")

    def test_le_itens_e_cria_uma_caixa_por_unidade(self):
        xml = xml_nfe(10, volumes=5, itens=[("A1", "7891000000011", 2, "Shampoo"), ("B2", "7891000000028", 3, "Sabonete")])
        res = servicos.importar_xmls(self.filial, self.sup, [("a.xml", xml)])
        nota = NotaFiscal.objects.get(numero="10")
        self.assertEqual(res.volumes, 5)
        self.assertEqual(list(nota.volumes.values_list("ean", flat=True)), ["7891000000011"] * 2 + ["7891000000028"] * 3)

    def test_bipa_pelo_codigo_da_caixa_entre_notas_e_rotas(self):
        ean = "7891000000011"
        arquivos = [("a.xml", xml_nfe(1, cidade="Florianópolis", itens=[("A1", ean, 2, "Shampoo")])),
                    ("b.xml", xml_nfe(2, cidade="Blumenau", itens=[("A1", ean, 1, "Shampoo")]))]
        ciclo = servicos.importar_xmls(self.filial, self.sup, arquivos).ciclos[0]
        ordem = servicos.registrar_chegada(ciclo, "AAA1111", "X", self.doca, self.sup)
        cores = [servicos.bipar_recebimento(ordem, ean, self.op)["cor"] for _ in range(4)]
        self.assertEqual(cores, ["verde", "verde", "verde", "amarelo"])
        self.assertEqual(servicos.finalizar_recebimento(ordem, self.op)["faltas"], 0)
        # a caixa vai para o staging bipado, se houver caixa daquele código para a rota dele
        self.assertEqual(servicos.bipar_staging("STG-R03", ean, self.op)["cor"], "verde")
        self.assertEqual(servicos.bipar_staging("STG-R01", ean, self.op)["cor"], "verde")
        self.assertEqual(servicos.bipar_staging("STG-R01", ean, self.op)["cor"], "verde")
        self.assertEqual(Volume.objects.get(nota__numero="2").staging, "STG-R03")
        # no carregamento, conta só as caixas da carga
        carga = servicos.criar_carga(self.filial, self.rota, self.veiculo, self.motorista, self.doca2, self.sup)
        servicos.definir_notas(carga, [n.pk for n in servicos.notas_disponiveis(self.rota)])
        servicos.liberar_carga(carga, self.sup)
        cores = [servicos.bipar_carregamento(carga, ean, self.op)["cor"] for _ in range(3)]
        self.assertEqual(cores, ["verde", "verde", "amarelo"])

    def test_fracoes_viram_caixa_mista(self):
        xml = xml_nfe(30, volumes=3, itens=[("A1", "7891000000011", 2, "Biscoito"), ("B2", "7891000000028", "0.25", "Bala"),
                                             ("C3", "7891000000035", "0.10", "Pirulito")])
        servicos.importar_xmls(self.filial, self.sup, [("a.xml", xml)])
        nota = NotaFiscal.objects.get(numero="30")
        self.assertEqual(nota.qtd_volumes, 3)
        mista = nota.volumes.get(sequencia=3)
        self.assertTrue(mista.descricao.startswith("Caixa mista"))
        ciclo = nota.ciclo
        ordem = servicos.registrar_chegada(ciclo, "AAA1111", "X", self.doca, self.sup)
        self.assertEqual(servicos.bipar_recebimento(ordem, "7891000000035", self.op)["cor"], "verde")
        mista.refresh_from_db()
        self.assertEqual(mista.status, Volume.RECEBIDO)

    def test_nota_sem_codigo_de_caixa_usa_volumes_do_transporte(self):
        xml = xml_nfe(20, volumes=3, itens=[("A1", "SEM GTIN", 2, "Granel")])
        res = servicos.importar_xmls(self.filial, self.sup, [("a.xml", xml)])
        self.assertEqual(res.volumes, 3)
        self.assertEqual(res.sem_codigo, ["NF 20"])


class EnderecoTest(Base):
    def test_gera_guarda_e_indica_onde_pegar(self):
        from .models import Endereco
        self.assertEqual(servicos.gerar_enderecos(self.filial, range(1, 3), range(1, 4), range(1, 3), range(1, 2)), 12)
        self.assertEqual(servicos.gerar_enderecos(self.filial, range(1, 2), range(1, 2), range(1, 2), range(1, 2)), 0)
        self.assertTrue(Endereco.objects.filter(codigo="02-03-2-1").exists())

        ean = "7891000000011"
        arquivos = [("a.xml", xml_nfe(1, cidade="Florianópolis", itens=[("A1", ean, 3, "Shampoo"), ("B2", "7891000000028", 1, "Sabonete")]))]
        ciclo = servicos.importar_xmls(self.filial, self.sup, arquivos).ciclos[0]
        ordem = servicos.registrar_chegada(ciclo, "AAA1111", "X", self.doca, self.sup)
        self.receber_tudo(ordem)
        self.assertEqual(servicos.staging_valido("01-01-1-1", self.filial), "01-01-1-1")
        self.assertEqual(servicos.bipar_staging("02-01-1-1", ean, self.op)["cor"], "verde")
        self.assertEqual(servicos.bipar_staging("01-01-1-1", ean, self.op)["cor"], "verde")
        self.assertEqual(servicos.bipar_staging("01-01-1-1", ean, self.op)["cor"], "verde")
        self.assertEqual(servicos.bipar_staging("01-01-1-1", ean, self.op)["cor"], "amarelo")  # todas já guardadas
        self.assertEqual(servicos.bipar_staging("STG-R01", "7891000000028", self.op)["cor"], "verde")
        conteudo = list(servicos.conteudo_local("01-01-1-1", self.filial))
        self.assertEqual(conteudo[0]["caixas"], 2)

        carga = servicos.criar_carga(self.filial, self.rota, self.veiculo, self.motorista, self.doca2, self.sup)
        servicos.definir_notas(carga, [n.pk for n in servicos.notas_disponiveis(self.rota)])
        servicos.liberar_carga(carga, self.sup)
        roteiro = servicos.roteiro_separacao(carga)
        self.assertEqual([(r["staging"], r["caixas"]) for r in roteiro], [("01-01-1-1", 2), ("02-01-1-1", 1), ("STG-R01", 1)])
        r = servicos.bipar_carregamento(carga, ean, self.op)
        self.assertIn("01-01-1-1", r["linha2"])  # sai da primeira posição do roteiro
        self.assertEqual(servicos.roteiro_separacao(carga)[0]["caixas"], 1)

    def test_codigo_de_barras_e_telas(self):
        from .codigo_barras import code128_svg
        svg = code128_svg("01-02-1-1")
        self.assertTrue(svg.startswith("<svg") and svg.count("<rect") > 10)
        servicos.gerar_enderecos(self.filial, range(1, 2), range(1, 3), range(1, 2), range(1, 2))
        self.client.login(username="sup", password="segredo1")
        for url in ["/enderecos/", "/enderecos/etiquetas/", "/enderecos/etiquetas/?stagings=1", "/rastrear/?q=01-01-1-1"]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)
        zpl = self.client.get("/enderecos/etiquetas/?formato=zpl").content.decode()
        self.assertEqual(zpl.count("^XA"), 2)
        resp = self.client.post("/enderecos/", {"rua_de": 3, "rua_ate": 3, "predio_de": 1, "predio_ate": 2, "nivel_de": 1,
                                                "nivel_ate": 2, "apto_de": 1, "apto_ate": 1})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.filial.enderecos.count(), 6)

    def test_imprime_direto_na_zebra(self):
        import socket
        import threading
        servidor = socket.socket()
        servidor.bind(("127.0.0.1", 0))
        servidor.listen(1)
        recebido = []

        def aceitar():
            conexao, _ = servidor.accept()
            with conexao:
                while dados := conexao.recv(65536):
                    recebido.append(dados)

        fio = threading.Thread(target=aceitar)
        fio.start()
        self.doca.impressora_ip = "127.0.0.1"
        self.doca.save()
        servicos.gerar_enderecos(self.filial, range(1, 2), range(1, 3), range(1, 2), range(1, 2))
        self.client.login(username="sup", password="segredo1")
        porta = servidor.getsockname()[1]
        original = socket.create_connection
        with mock.patch("operacao.servicos.socket.create_connection",
                        lambda destino, timeout=None: original(("127.0.0.1", porta), timeout=timeout)):
            resp = self.client.post("/enderecos/etiquetas/", {"formato": "zpl", "doca": self.doca.pk}, follow=True)
        fio.join(5)
        servidor.close()
        self.assertContains(resp, "2 etiquetas enviadas")
        self.assertEqual(b"".join(recebido).decode().count("^XA"), 2)


class TurnoTest(Base):
    def test_terceiro_turno_conta_no_dia_que_comecou(self):
        tz = timezone.get_current_timezone()
        madrugada = datetime(2026, 12, 11, 3, 0, tzinfo=tz)
        self.assertEqual(self.turno3.dia_do_turno(madrugada), madrugada.date() - timedelta(days=1))
        noite = datetime(2026, 12, 10, 23, 0, tzinfo=tz)
        self.assertEqual(self.turno3.dia_do_turno(noite), noite.date())
        self.assertEqual(self.turno1.dia_do_turno(madrugada), madrugada.date())

    def test_produtividade_pela_equipe_do_cadastro(self):
        self.op.equipe = self.turno3
        self.op.save()
        ciclo = self.importar((1, 2, "Florianópolis")).ciclos[0]
        ordem = servicos.registrar_chegada(ciclo, "AAA1111", "X", self.doca, self.sup)
        tz = timezone.get_current_timezone()
        agora = timezone.now()
        madrugada = timezone.localtime(agora).replace(hour=2, minute=0)
        if madrugada > agora:
            madrugada -= timedelta(days=1)
        for vol in ordem.volumes():
            servicos.bipar_recebimento(ordem, vol.codigo, self.op, lido_em=madrugada.astimezone(tz))
        leitura = Leitura.objects.filter(resultado=Leitura.OK).first()
        self.assertEqual(leitura.dia_turno, madrugada.date() - timedelta(days=1))
        self.assertEqual(leitura.equipe, self.turno3)
        cab, linhas = produtividade(self.filial, leitura.dia_turno, leitura.dia_turno)
        self.assertEqual(linhas[0][2], "3º turno")
        self.assertEqual(linhas[0][3], 2)


class TelasTest(Base):
    def test_telas_abrem(self):
        ciclo = self.importar((1, 2, "Florianópolis")).ciclos[0]
        ordem = servicos.registrar_chegada(ciclo, "AAA1111", "X", self.doca, self.sup)
        self.receber_tudo(ordem)
        carga = servicos.criar_carga(self.filial, self.rota, self.veiculo, self.motorista, self.doca2, self.sup)
        self.client.login(username="sup", password="segredo1")
        urls = ["/painel/", "/importar/", f"/ciclos/{ciclo.pk}/", "/recebimentos/", f"/recebimentos/{ordem.pk}/",
                f"/recebimentos/{ordem.pk}/?imprimir=1", "/cargas/", f"/cargas/{carga.pk}/", f"/cargas/{carga.pk}/romaneio/",
                "/pendencias/", "/rastrear/?q=1", "/coletor/", "/coletor/sw.js"]
        urls += [f"/relatorios/{n}/" for n in ["entradas-saidas", "produtividade", "parados", "divergencias", "tempo-cd"]]
        urls += [f"/cadastros/{n}/" for n in ["filiais", "equipes", "clientes", "transportadoras", "veiculos", "motoristas", "docas", "rotas", "usuarios"]]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)
        resp = self.client.get("/relatorios/produtividade/?excel=1")
        self.assertEqual(resp["Content-Type"].split(";")[0], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    def test_operador_nao_entra_no_web(self):
        self.client.login(username="op", password="segredo1")
        self.assertRedirects(self.client.get("/painel/"), "/coletor/")

    def test_api_coletor(self):
        ciclo = self.importar((1, 2, "Florianópolis")).ciclos[0]
        ordem = servicos.registrar_chegada(ciclo, "AAA1111", "X", self.doca, self.sup)
        self.client.login(username="op", password="segredo1")
        lista = self.client.get("/api/ordens/").json()["ordens"]
        self.assertEqual(lista[0]["codigo"], ordem.codigo)
        vols = self.client.get(f"/api/ordens/{ordem.pk}/").json()["volumes"]
        r = self.client.post(f"/api/ordens/{ordem.pk}/bipar/", {"codigo": vols[0]["codigo"], "lido_em": timezone.now().isoformat()},
                             content_type="application/json").json()
        self.assertEqual(r["cor"], "verde")
        self.assertEqual(r["lidos"], 1)
        r = self.client.post(f"/api/ordens/{ordem.pk}/finalizar/", {}, content_type="application/json").json()
        self.assertEqual(r["faltas"], 1)
        r = self.client.post("/api/staging/validar/", {"staging": "stg-r01"}, content_type="application/json").json()
        self.assertEqual(r["staging"], "STG-R01")
        r = self.client.get("/api/consulta/", {"codigo": vols[0]["codigo"]}).json()
        self.assertEqual(r["status"], "Recebido")


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", DEFAULT_FROM_EMAIL="cd@cdlog.com.br",
                   SSW_API_DOMINIO="CDL", SSW_API_USUARIO="api", SSW_API_SENHA="x", SSW_API_CNPJ="28612105000110", SSW_UNIDADE="BIG")
class ControleRecebimentoTest(Base):
    def setUp(self):
        super().setUp()
        cache.clear()
        ciclo = self.importar((10, 3, "Florianópolis"), (11, 2, "São José"), (12, 1, "Florianópolis")).ciclos[0]
        self.ordem = servicos.registrar_chegada(ciclo, "AAA1111", "Carlos", self.doca, self.sup)
        v10 = list(NotaFiscal.objects.get(numero="10").volumes.all())
        v11 = list(NotaFiscal.objects.get(numero="11").volumes.all())
        v12 = list(NotaFiscal.objects.get(numero="12").volumes.all())
        inicio = timezone.now() - timedelta(minutes=50)
        # NF 10: 1 de 3 caixas falta; NF 11: 1 caixa avariada; NF 12 ok
        servicos.bipar_recebimento(self.ordem, v10[0].codigo, self.op, lido_em=inicio)
        servicos.bipar_recebimento(self.ordem, v10[1].codigo, self.op, lido_em=inicio + timedelta(minutes=10))
        servicos.registrar_avaria(self.ordem, v11[0].codigo, self.op, observacao="caixa molhada")
        servicos.bipar_recebimento(self.ordem, v11[1].codigo, self.op, lido_em=inicio + timedelta(minutes=20))
        servicos.bipar_recebimento(self.ordem, v12[0].codigo, self.op, lido_em=inicio + timedelta(minutes=45))
        servicos.bipar_recebimento(self.ordem, "CODIGO-ESTRANHO", self.op)
        self.resultado = servicos.finalizar_recebimento(self.ordem, self.op)
        self.ordem.refresh_from_db()
        self.inicio = inicio

    def test_descarga_vem_do_coletor(self):
        self.assertEqual(self.ordem.inicio_descarga, self.inicio)
        # a avaria registrada agora é a última caixa bipada
        self.assertGreaterEqual(self.ordem.fim_descarga, self.inicio + timedelta(minutes=45))
        self.assertIn("às", self.resultado["descarga"])

    def test_dados_e_notas_com_ocorrencia(self):
        d = controle.dados_controle(self.ordem)
        self.assertEqual((d["qtd_notas"], d["volumes"]), (3, 6))
        self.assertEqual(d["origem"], "Joinville/SC")
        self.assertEqual(d["transportadora"], "Transportes Rápido Sul")
        self.assertTrue(d["tem_ocorrencia"])
        motivos = sorted((l["nota"].numero if l["nota"] else "-", l["motivo"], l["quant"]) for l in d["linhas"])
        self.assertEqual(motivos, [("-", "Sobra", 1), ("10", "Falta", 1), ("11", "Avaria: caixa molhada", 1)])
        notas = [(n["nota"].numero, n["tipo"]) for n in d["notas_ocorrencia"]]
        self.assertEqual(sorted(notas), [("10", Divergencia.FALTA), ("11", Divergencia.AVARIA)])
        self.assertTrue(controle.pdf_controle(self.ordem).startswith(b"%PDF"))

    def test_falta_liberada_para_nova_bipagem_nao_conta(self):
        servicos.pedir_nova_bipagem(self.ordem, self.sup)
        self.ordem.refresh_from_db()
        tipos = {l["tipo"] for l in controle.linhas_ocorrencia(self.ordem)}
        self.assertEqual(tipos, {Divergencia.AVARIA})

    def test_email_para_os_emails_do_cliente(self):
        cliente = self.ordem.ciclo.cliente
        with self.assertRaises(ErroOperacao):
            controle.enviar_email(self.ordem, self.sup)
        cliente.emails_ocorrencia = "logistica@cliente.com.br; sac@cliente.com.br\nlogistica@cliente.com.br"
        cliente.save()
        controle.enviar_email(self.ordem, self.sup)
        self.assertEqual(len(mail.outbox), 1)
        m = mail.outbox[0]
        self.assertEqual(m.to, ["logistica@cliente.com.br", "sac@cliente.com.br"])
        self.assertIn("com ocorrência", m.subject)
        self.assertIn("NF 10", m.body)
        self.assertIn("falta de 1 caixa", m.body)
        self.assertEqual(m.attachments[0][2], "application/pdf")
        self.ordem.refresh_from_db()
        self.assertIsNotNone(self.ordem.email_enviado_em)

    def test_envia_ocorrencias_ao_ssw(self):
        chamadas = []

        def falso_post(url, corpo, cabecalhos=None):
            chamadas.append((url, corpo, cabecalhos))
            if url.endswith("generateToken"):
                return 200, {"sucess": True, "token": "tok123"}
            return 201, {"codigo": "201", "descricao": "OCORRENCIA PROCESSADA COM SUCESSO", "protocolo": "999"}

        with mock.patch("operacao.ssw_api._post", side_effect=falso_post):
            r = controle.enviar_ocorrencias_ssw(self.ordem, self.sup)
        self.assertEqual(r, {"enviadas": 2, "erros": 0})
        envios = [c for c in chamadas if c[0].endswith("ocorrenciaParceiro")]
        self.assertEqual(len(envios), 2)
        self.assertEqual(envios[0][2], {"authorization": "tok123"})
        codigos = sorted((c[1]["nf"]["numeroNFe"], c[1]["ocorrencia"]["codigo"]) for c in envios)
        self.assertEqual(codigos, [(10, 41), (11, 53)])
        corpo = envios[0][1]
        self.assertEqual(corpo["ocorrencia"]["unidade"], "BIG")
        self.assertEqual(corpo["cnpjRemetente"], "11222333000181")
        self.assertEqual(corpo["cte"], {"chaveCTe": ""})
        self.assertRegex(corpo["ocorrencia"]["dataHoraEvento"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d-03:00$")
        self.assertNotIn("ê", corpo["ocorrencia"]["complemento"])
        self.assertEqual(OcorrenciaSSW.objects.filter(status=OcorrenciaSSW.ENVIADA, protocolo="999").count(), 2)
        with self.assertRaises(ErroOperacao):  # nada mais a enviar
            controle.enviar_ocorrencias_ssw(self.ordem, self.sup)

    def test_erro_do_ssw_fica_registrado(self):
        def falso_post(url, corpo, cabecalhos=None):
            if url.endswith("generateToken"):
                return 200, {"sucess": True, "token": "tok"}
            return 400, {"codigo": "400", "descricao": "NOTA FISCAL NAO ENCONTRADA"}

        with mock.patch("operacao.ssw_api._post", side_effect=falso_post):
            r = controle.enviar_ocorrencias_ssw(self.ordem, self.sup)
        self.assertEqual(r["erros"], 2)
        oc = OcorrenciaSSW.objects.first()
        self.assertEqual((oc.status, oc.resposta), (OcorrenciaSSW.ERRO, "NOTA FISCAL NAO ENCONTRADA"))

    def test_tela_do_controle(self):
        self.client.login(username="sup", password="segredo1")
        url = f"/recebimentos/{self.ordem.pk}/"
        resp = self.client.get(url + "?aba=controle")
        self.assertContains(resp, "Joinville/SC")
        self.assertContains(resp, "Enviar ocorrências ao SSW")
        self.assertEqual(self.client.get(url + "?pdf=1")["Content-Type"], "application/pdf")
        dados = {"acao": "controle", "aba": "controle", "chegada": "2026-12-15T08:10", "inicio_descarga": "2026-12-15T08:30",
                 "fim_descarga": "2026-12-15T09:15", "saida": "2026-12-15", "motorista": "Carlos", "transportadora": "TRS",
                 "tipo_veiculo": "Truck", "placa": "aaa-1111", "placa_carreta": "", "transporte": "Dedicado", "cubagem_m3": "32,5",
                 "lacre": "L1", "paletes_pbr": "10", "paletes_chep": "2", "paletes_descartaveis": "0", "paletes_quebrados": "1",
                 "tipo_carga": "PAL", "lancado_kpi": "on"}
        self.assertRedirects(self.client.post(url, dados), url + "?aba=controle")
        self.ordem.refresh_from_db()
        self.assertEqual((self.ordem.paletes_pbr, self.ordem.tipo_veiculo, self.ordem.placa, self.ordem.lancado_kpi),
                         (10, "Truck", "AAA1111", True))
        self.assertEqual(timezone.localtime(self.ordem.inicio_descarga).strftime("%H:%M"), "08:30")
        self.assertEqual(self.client.get("/cadastros/clientes/").status_code, 200)


class PaletesTest(Base):
    def setUp(self):
        super().setUp()
        ciclo = self.importar((20, 2, "Florianópolis")).ciclos[0]
        self.ordem = servicos.registrar_chegada(ciclo, "AAA1111", "Carlos", self.doca, self.sup)
        self.receber_tudo(self.ordem)
        self.client.login(username="sup", password="segredo1")
        self.url = f"/recebimentos/{self.ordem.pk}/"
        self.dados = {"acao": "controle", "aba": "controle", "chegada": "2026-12-15T08:10", "motorista": "Carlos",
                      "placa": "AAA1111", "paletes_pbr": "0", "paletes_chep": "0", "paletes_descartaveis": "0", "paletes_quebrados": "0"}

    def salvar(self, **extra):
        self.client.post(self.url, {**self.dados, **extra})
        self.ordem.refresh_from_db()

    def test_tipo_de_carga_obrigatorio_e_paletes_obrigatorios_se_paletizada(self):
        self.salvar(transporte="X")
        self.assertEqual(self.ordem.transporte, "")  # não salvou sem marcar paletizada/batida
        self.salvar(tipo_carga="PAL")
        self.assertEqual(self.ordem.tipo_carga, "")  # paletizada sem quantidade não salva
        self.salvar(tipo_carga="BAT", paletes_pbr="5")
        self.assertEqual((self.ordem.tipo_carga, self.ordem.paletes_pbr), ("BAT", 0))
        self.assertFalse(MovimentoPalete.objects.exists())

    def test_recebimento_paletizado_lanca_entrada_e_corrige(self):
        self.salvar(tipo_carga="PAL", paletes_pbr="10", paletes_chep="2")
        self.assertTrue(self.ordem.lancado_paletes)
        por_tipo, por_cliente = paletes.saldos(self.filial)
        self.assertEqual((por_tipo["PBR"], por_tipo["CHE"]), (10, 2))
        self.assertEqual(por_cliente[0]["total"], 12)
        self.salvar(tipo_carga="PAL", paletes_pbr="8")  # corrigiu: refaz a entrada
        por_tipo, _ = paletes.saldos(self.filial)
        self.assertEqual((por_tipo["PBR"], por_tipo["CHE"]), (8, 0))

    def test_saida_nao_passa_do_saldo(self):
        self.salvar(tipo_carga="PAL", paletes_pbr="4")
        with self.assertRaises(ErroOperacao):
            paletes.registrar(self.filial, self.sup, MovimentoPalete.SAIDA, "PBR", 5)
        resp = self.client.post("/paletes/", {"sentido": "SAI", "tipo": "PBR", "quantidade": "3", "cliente": self.ordem.ciclo.cliente.pk,
                                              "motivo": "Devolução ao cliente", "documento": "VP 123"})
        self.assertRedirects(resp, "/paletes/")
        por_tipo, por_cliente = paletes.saldos(self.filial)
        self.assertEqual(por_tipo["PBR"], 1)
        self.assertEqual(self.client.get("/paletes/").status_code, 200)
        self.assertEqual(self.client.get("/paletes/?excel=1").status_code, 200)
        self.assertTrue(controle.pdf_controle(self.ordem).startswith(b"%PDF"))
