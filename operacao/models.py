"""Modelo de dados do Cross docking.

Objetos principais, na ordem do fluxo:
Ciclo (lote de NF-e importado) -> OrdemRecebimento (bipagem de entrada)
-> Volume em staging da Rota -> Carga (bipagem de saída) -> arquivo SSW.

Toda bipagem vira uma Leitura, que nunca é apagada. Exceções autorizadas pelo
supervisor viram um Evento.
"""
import re
import unicodedata
from datetime import timedelta

from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils import timezone


def normalizar(texto):
    """Maiúsculas, sem acento e sem espaços extras (para comparar cidades)."""
    texto = unicodedata.normalize("NFKD", texto or "")
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return " ".join(texto.upper().split())


# ---------------------------------------------------------------- cadastros


class Filial(models.Model):
    nome = models.CharField(max_length=100)
    cnpj = models.CharField("CNPJ", max_length=18, blank=True)

    class Meta:
        verbose_name_plural = "filiais"
        ordering = ["nome"]

    def __str__(self):
        return self.nome


DIAS_SEMANA = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]


class Equipe(models.Model):
    """Equipe de turno. Dias = dígitos de 0 (segunda) a 6 (domingo), como '01234'."""

    filial = models.ForeignKey(Filial, on_delete=models.PROTECT, related_name="equipes")
    nome = models.CharField(max_length=50)
    inicio = models.TimeField("início")
    fim = models.TimeField()
    dias = models.CharField(max_length=7, help_text="0=segunda ... 6=domingo, por exemplo 01234")

    class Meta:
        ordering = ["filial", "nome"]

    def __str__(self):
        return self.nome

    @property
    def vira_o_dia(self):
        return self.fim <= self.inicio

    def dias_texto(self):
        return ", ".join(DIAS_SEMANA[int(d)] for d in self.dias if d.isdigit() and int(d) < 7)

    def dia_do_turno(self, momento):
        """Dia a que a produção pertence: o dia em que o turno começou.

        Para turnos que viram o dia (22h–7h), uma bipagem às 3h conta no dia anterior.
        """
        local = timezone.localtime(momento)
        if self.vira_o_dia and local.time() < self.fim:
            return local.date() - timedelta(days=1)
        return local.date()


class Usuario(AbstractUser):
    SUPERVISOR = "SUP"
    OPERADOR = "OPE"
    PERFIS = [(SUPERVISOR, "Supervisor"), (OPERADOR, "Operador")]

    nome = models.CharField(max_length=100, blank=True)
    perfil = models.CharField(max_length=3, choices=PERFIS, default=OPERADOR)
    filial = models.ForeignKey(Filial, on_delete=models.PROTECT, null=True, blank=True)
    equipe = models.ForeignKey(Equipe, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="equipe (turno)")

    class Meta:
        verbose_name = "usuário"
        ordering = ["nome", "username"]

    def __str__(self):
        return self.nome or self.username

    @property
    def is_supervisor(self):
        return self.perfil == self.SUPERVISOR or self.is_superuser


class Cliente(models.Model):
    cnpj = models.CharField("CNPJ", max_length=14, unique=True)
    razao_social = models.CharField("razão social", max_length=150)
    lead_time_dias = models.PositiveIntegerField("prazo de saída (dias)", default=2)
    emails_ocorrencia = models.TextField(
        "e-mails para ocorrência", blank=True,
        help_text="Quem recebe o Controle de Recebimento e as ocorrências. Um por linha (ou separados por ; ou vírgula).",
    )

    class Meta:
        ordering = ["razao_social"]

    def __str__(self):
        return self.razao_social

    def lista_emails(self):
        partes = re.split(r"[\s;,]+", self.emails_ocorrencia or "")
        return list(dict.fromkeys(p.strip() for p in partes if "@" in p))


class Transportadora(models.Model):
    cnpj = models.CharField("CNPJ", max_length=14, blank=True)
    nome = models.CharField(max_length=150)

    class Meta:
        ordering = ["nome"]

    def __str__(self):
        return self.nome


class Veiculo(models.Model):
    placa = models.CharField(max_length=8, unique=True)
    tipo = models.CharField(max_length=40, blank=True)
    capacidade_kg = models.PositiveIntegerField("capacidade (kg)", default=0)
    transportadora = models.ForeignKey(Transportadora, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        verbose_name = "veículo"
        ordering = ["placa"]

    def __str__(self):
        return self.placa


class Motorista(models.Model):
    nome = models.CharField(max_length=100)
    cpf = models.CharField("CPF", max_length=14, blank=True)

    class Meta:
        ordering = ["nome"]

    def __str__(self):
        return self.nome


class Doca(models.Model):
    filial = models.ForeignKey(Filial, on_delete=models.PROTECT, related_name="docas")
    codigo = models.CharField("código", max_length=10)
    impressora_ip = models.CharField(
        "IP da impressora Zebra", max_length=50, blank=True,
        help_text="Opcional. Ex.: 192.168.0.50 (porta 9100) para imprimir etiqueta de volume sem etiqueta.",
    )

    class Meta:
        ordering = ["codigo"]
        unique_together = [("filial", "codigo")]

    def __str__(self):
        return self.codigo

    def ocupacao(self):
        """Ordem de recebimento ou carga que ocupa a doca agora (ou None)."""
        ordem = self.ordens.filter(status__in=OrdemRecebimento.ABERTAS).first()
        if ordem:
            return ordem
        return self.cargas.exclude(status=Carga.EXPEDIDA).first()


class Rota(models.Model):
    filial = models.ForeignKey(Filial, on_delete=models.PROTECT, related_name="rotas")
    codigo = models.CharField("código", max_length=10)
    nome = models.CharField(max_length=60)
    cidades = models.TextField(help_text="Uma cidade por linha. Use CIDADE/UF quando houver cidades com o mesmo nome.")
    staging = models.CharField("código de barras do staging", max_length=30, unique=True)

    class Meta:
        ordering = ["codigo"]
        unique_together = [("filial", "codigo")]

    def __str__(self):
        return f"{self.codigo} {self.nome}"

    def lista_cidades(self):
        return [normalizar(c) for c in self.cidades.splitlines() if c.strip()]

    @classmethod
    def para_cidade(cls, filial, cidade, uf=""):
        alvo = normalizar(cidade)
        alvo_uf = f"{alvo}/{normalizar(uf)}"
        for rota in cls.objects.filter(filial=filial):
            cidades = rota.lista_cidades()
            if alvo_uf in cidades or alvo in cidades:
                return rota
        return None


STAGING_PENDENCIAS = "PENDENCIAS"


class Endereco(models.Model):
    """Posição palete do depósito: rua, prédio (coluna), nível (altura) e apartamento.

    O código (ex.: 01-02-1-1) vai na etiqueta de código de barras colada na posição.
    """

    filial = models.ForeignKey(Filial, on_delete=models.PROTECT, related_name="enderecos")
    rua = models.PositiveSmallIntegerField()
    predio = models.PositiveSmallIntegerField("prédio")
    nivel = models.PositiveSmallIntegerField("nível")
    apartamento = models.PositiveSmallIntegerField()
    codigo = models.CharField("código", max_length=20, unique=True)
    ativo = models.BooleanField(default=True)

    class Meta:
        verbose_name = "endereço"
        ordering = ["rua", "predio", "nivel", "apartamento"]
        unique_together = [("filial", "rua", "predio", "nivel", "apartamento")]

    def __str__(self):
        return self.codigo

    @staticmethod
    def montar_codigo(rua, predio, nivel, apartamento):
        return f"{rua:02d}-{predio:02d}-{nivel}-{apartamento}"

# ---------------------------------------------------------------- operação


class Ciclo(models.Model):
    """Lote de NF-e importado de uma vez (um por carga recebida)."""

    filial = models.ForeignKey(Filial, on_delete=models.PROTECT)
    codigo = models.CharField("código", max_length=20, unique=True)
    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT)
    importado_em = models.DateTimeField(default=timezone.now)
    importado_por = models.ForeignKey(Usuario, on_delete=models.PROTECT, related_name="+")
    prazo_saida = models.DateField("prazo de saída")

    class Meta:
        ordering = ["-importado_em"]

    def __str__(self):
        return self.codigo


class OrdemRecebimento(models.Model):
    AGUARDANDO = "AGU"
    EM_CONFERENCIA = "CON"
    COM_DIVERGENCIA = "DIV"
    CONCLUIDA = "OK"
    STATUS = [
        (AGUARDANDO, "Aguardando"),
        (EM_CONFERENCIA, "Em conferência"),
        (COM_DIVERGENCIA, "Com divergência"),
        (CONCLUIDA, "Concluída"),
    ]
    ABERTAS = [AGUARDANDO, EM_CONFERENCIA, COM_DIVERGENCIA]

    filial = models.ForeignKey(Filial, on_delete=models.PROTECT)
    codigo = models.CharField("código", max_length=20, unique=True)
    ciclo = models.OneToOneField(Ciclo, on_delete=models.PROTECT, related_name="ordem")
    placa = models.CharField(max_length=8)
    motorista = models.CharField(max_length=100)
    doca = models.ForeignKey(Doca, on_delete=models.PROTECT, related_name="ordens")
    lacre = models.CharField(max_length=40, blank=True)
    observacao = models.TextField("observação", blank=True)
    status = models.CharField(max_length=3, choices=STATUS, default=AGUARDANDO)
    chegada = models.DateTimeField(default=timezone.now)
    inicio_conferencia = models.DateTimeField(null=True, blank=True)
    fim_conferencia = models.DateTimeField(null=True, blank=True)
    concluida_em = models.DateTimeField(null=True, blank=True)
    finalizada_por = models.ForeignKey(Usuario, on_delete=models.PROTECT, null=True, blank=True, related_name="+")

    # Controle de Recebimento (documento entregue ao cliente)
    # descarga: primeira e última caixa bipada no coletor (hora do coletor); o supervisor pode corrigir
    inicio_descarga = models.DateTimeField("início da descarga", null=True, blank=True)
    fim_descarga = models.DateTimeField("fim da descarga", null=True, blank=True)
    saida = models.DateField("data da saída", null=True, blank=True)
    placa_carreta = models.CharField("placa da carreta", max_length=8, blank=True)
    tipo_veiculo = models.CharField("veículo", max_length=40, blank=True)
    transportadora = models.CharField("transportadora", max_length=150, blank=True)
    transporte = models.CharField("transporte", max_length=40, blank=True, help_text="Ex.: dedicado, fracionado")
    cubagem_m3 = models.DecimalField("cubagem (m³)", max_digits=9, decimal_places=3, null=True, blank=True)
    PALETIZADA = "PAL"
    BATIDA = "BAT"
    TIPOS_CARGA = [(PALETIZADA, "Paletizada"), (BATIDA, "Batida")]
    tipo_carga = models.CharField("carga", max_length=3, choices=TIPOS_CARGA, blank=True)
    paletes_pbr = models.PositiveIntegerField("paletes PBR", default=0)
    paletes_chep = models.PositiveIntegerField("paletes CHEP", default=0)
    paletes_descartaveis = models.PositiveIntegerField("paletes descartáveis", default=0)
    paletes_quebrados = models.PositiveIntegerField("paletes quebrados", default=0)
    lancado_kpi = models.BooleanField("lançado no KPI", default=False)
    email_enviado_em = models.DateTimeField("e-mail enviado em", null=True, blank=True)
    email_enviado_para = models.CharField("e-mail enviado para", max_length=500, blank=True)

    class Meta:
        verbose_name = "ordem de recebimento"
        verbose_name_plural = "ordens de recebimento"
        ordering = ["-chegada"]

    def __str__(self):
        return self.codigo

    def volumes(self):
        return Volume.objects.filter(nota__ciclo=self.ciclo)

    @property
    def total_paletes(self):
        return self.paletes_pbr + self.paletes_chep + self.paletes_descartaveis + self.paletes_quebrados

    @property
    def lancado_paletes(self):
        """O Controle de Paletes é lançado sozinho: a entrada no estoque de paletes sai do recebimento."""
        return self.movimentos_palete.exists()


class Carga(models.Model):
    EM_MONTAGEM = "MON"
    LIBERADA = "LIB"
    EM_CARREGAMENTO = "CAR"
    EXPEDIDA = "EXP"
    STATUS = [
        (EM_MONTAGEM, "Em montagem"),
        (LIBERADA, "Liberada"),
        (EM_CARREGAMENTO, "Em carregamento"),
        (EXPEDIDA, "Expedida"),
    ]

    filial = models.ForeignKey(Filial, on_delete=models.PROTECT)
    codigo = models.CharField("código", max_length=20, unique=True)
    rota = models.ForeignKey(Rota, on_delete=models.PROTECT)
    veiculo = models.ForeignKey(Veiculo, on_delete=models.PROTECT, verbose_name="veículo")
    motorista = models.ForeignKey(Motorista, on_delete=models.PROTECT)
    doca = models.ForeignKey(Doca, on_delete=models.PROTECT, related_name="cargas")
    status = models.CharField(max_length=3, choices=STATUS, default=EM_MONTAGEM)
    lacre = models.CharField(max_length=40, blank=True)
    criada_em = models.DateTimeField(default=timezone.now)
    criada_por = models.ForeignKey(Usuario, on_delete=models.PROTECT, related_name="+")
    liberada_em = models.DateTimeField(null=True, blank=True)
    inicio_carregamento = models.DateTimeField(null=True, blank=True)
    fim_carregamento = models.DateTimeField(null=True, blank=True)
    carregamento_por = models.ForeignKey(Usuario, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    expedida_em = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-criada_em"]

    def __str__(self):
        return self.codigo

    def volumes(self):
        return Volume.objects.filter(nota__carga=self)


class NotaFiscal(models.Model):
    AGUARDANDO = "AGU"
    NO_CD = "CD"
    EXPEDIDA = "EXP"
    STATUS = [(AGUARDANDO, "Aguardando chegada"), (NO_CD, "No CD"), (EXPEDIDA, "Expedida")]

    ciclo = models.ForeignKey(Ciclo, on_delete=models.CASCADE, related_name="notas")
    chave = models.CharField(max_length=44, unique=True)
    numero = models.CharField("número", max_length=12)
    serie = models.CharField("série", max_length=5, blank=True)
    emissao = models.DateField("emissão", null=True, blank=True)
    destinatario = models.CharField("destinatário", max_length=150)
    destinatario_doc = models.CharField("CNPJ/CPF do destinatário", max_length=14, blank=True)
    cidade = models.CharField(max_length=80)
    uf = models.CharField("UF", max_length=2)
    qtd_volumes = models.PositiveIntegerField("volumes")
    peso_kg = models.DecimalField("peso (kg)", max_digits=12, decimal_places=3, default=0)
    valor = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    rota = models.ForeignKey(Rota, on_delete=models.SET_NULL, null=True, blank=True, related_name="notas")
    carga = models.ForeignKey(Carga, on_delete=models.SET_NULL, null=True, blank=True, related_name="notas")
    status = models.CharField(max_length=3, choices=STATUS, default=AGUARDANDO)
    xml = models.TextField(blank=True)

    class Meta:
        verbose_name = "nota fiscal"
        verbose_name_plural = "notas fiscais"
        ordering = ["numero"]

    def __str__(self):
        return f"NF {self.numero}"


class Volume(models.Model):
    ESPERADO = "ESP"
    RECEBIDO = "REC"
    EM_STAGING = "STG"
    CARREGADO = "CAR"
    EXPEDIDO = "EXP"
    PENDENCIA = "PEN"
    FALTA = "FAL"
    STATUS = [
        (ESPERADO, "Esperado"),
        (RECEBIDO, "Recebido"),
        (EM_STAGING, "Em staging"),
        (CARREGADO, "Carregado"),
        (EXPEDIDO, "Expedido"),
        (PENDENCIA, "Pendência"),
        (FALTA, "Falta aceita"),
    ]
    NO_CD = [RECEBIDO, EM_STAGING, PENDENCIA]

    nota = models.ForeignKey(NotaFiscal, on_delete=models.CASCADE, related_name="volumes")
    sequencia = models.PositiveIntegerField("sequência")
    codigo = models.CharField(
        "código interno", max_length=80, unique=True,
        help_text="Chave da NF-e + sequência (ex.: chave-001). Vai na etiqueta impressa pela CDLog.",
    )
    # código da caixa, vindo do item da NF-e (det/prod): é o que o operador bipa
    ean = models.CharField("código de barras (cEAN)", max_length=14, blank=True, db_index=True)
    ean_trib = models.CharField("código de barras tributável (cEANTrib)", max_length=14, blank=True, db_index=True)
    produto = models.CharField("código do produto (cProd)", max_length=60, blank=True, db_index=True)
    descricao = models.CharField("descrição", max_length=120, blank=True)
    outros_codigos = models.CharField(
        "outros códigos", max_length=255, blank=True,
        help_text="Caixa mista (itens fracionados): códigos dos outros itens que vão nela.",
    )
    status = models.CharField(max_length=3, choices=STATUS, default=ESPERADO)
    staging = models.CharField(max_length=30, blank=True)
    avaria = models.BooleanField(default=False)
    recebido_em = models.DateTimeField(null=True, blank=True)
    expedido_em = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["nota", "sequencia"]
        unique_together = [("nota", "sequencia")]

    def __str__(self):
        return self.codigo

    @property
    def rota(self):
        return self.nota.rota


class Leitura(models.Model):
    """Registro imutável de cada bipagem no coletor."""

    RECEBIMENTO = "REC"
    STAGING = "STG"
    CARREGAMENTO = "CAR"
    ETAPAS = [(RECEBIMENTO, "Recebimento"), (STAGING, "Staging"), (CARREGAMENTO, "Carregamento")]

    OK = "OK"
    REPETIDA = "REP"
    INVALIDA = "INV"
    BLOQUEADA = "BLQ"
    RESULTADOS = [(OK, "OK"), (REPETIDA, "Já bipado"), (INVALIDA, "Inválida / outra ordem"), (BLOQUEADA, "Bloqueada")]

    etapa = models.CharField(max_length=3, choices=ETAPAS)
    resultado = models.CharField(max_length=3, choices=RESULTADOS)
    codigo_lido = models.CharField("código lido", max_length=80)
    volume = models.ForeignKey(Volume, on_delete=models.PROTECT, null=True, blank=True, related_name="leituras")
    ordem = models.ForeignKey(OrdemRecebimento, on_delete=models.PROTECT, null=True, blank=True, related_name="leituras")
    carga = models.ForeignKey(Carga, on_delete=models.PROTECT, null=True, blank=True, related_name="leituras")
    staging = models.CharField(max_length=30, blank=True)
    mensagem = models.CharField(max_length=200, blank=True)
    usuario = models.ForeignKey(Usuario, on_delete=models.PROTECT, related_name="leituras")
    equipe = models.ForeignKey(Equipe, on_delete=models.SET_NULL, null=True, blank=True)
    dia_turno = models.DateField("dia do turno")
    lido_em = models.DateTimeField("lido no coletor", default=timezone.now)
    recebido_em = models.DateTimeField("recebido no servidor", auto_now_add=True)

    class Meta:
        ordering = ["-lido_em"]
        indexes = [models.Index(fields=["dia_turno", "usuario"])]


class Divergencia(models.Model):
    FALTA = "FAL"
    SOBRA = "SOB"
    AVARIA = "AVA"
    TIPOS = [(FALTA, "Falta"), (SOBRA, "Sobra"), (AVARIA, "Avaria")]

    ABERTA = "ABE"
    ACEITA = "ACE"
    LIBERADA = "LIB"
    STATUS = [(ABERTA, "Aberta"), (ACEITA, "Aceita"), (LIBERADA, "Liberada")]

    tipo = models.CharField(max_length=3, choices=TIPOS)
    status = models.CharField(max_length=3, choices=STATUS, default=ABERTA)
    ordem = models.ForeignKey(OrdemRecebimento, on_delete=models.PROTECT, null=True, blank=True, related_name="divergencias")
    volume = models.ForeignKey(Volume, on_delete=models.PROTECT, null=True, blank=True, related_name="divergencias")
    codigo_lido = models.CharField(max_length=80, blank=True)
    foto = models.FileField(upload_to="avarias/%Y/%m/", null=True, blank=True)
    observacao = models.CharField("observação", max_length=200, blank=True)
    criada_em = models.DateTimeField(default=timezone.now)
    criada_por = models.ForeignKey(Usuario, on_delete=models.PROTECT, related_name="+")
    resolvida_em = models.DateTimeField(null=True, blank=True)
    resolvida_por = models.ForeignKey(Usuario, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    motivo = models.CharField(max_length=200, blank=True)

    class Meta:
        verbose_name = "divergência"
        ordering = ["-criada_em"]


class MovimentoPalete(models.Model):
    """Estoque de paletes: cada entrada ou saída. O recebimento paletizado lança a entrada sozinho."""

    ENTRADA = "ENT"
    SAIDA = "SAI"
    SENTIDOS = [(ENTRADA, "Entrada"), (SAIDA, "Saída")]
    PBR = "PBR"
    CHEP = "CHE"
    DESCARTAVEL = "DES"
    QUEBRADO = "QUE"
    TIPOS = [(PBR, "PBR"), (CHEP, "CHEP"), (DESCARTAVEL, "Descartável"), (QUEBRADO, "Quebrado")]
    # campo do Controle de Recebimento de cada tipo
    CAMPO_ORDEM = {PBR: "paletes_pbr", CHEP: "paletes_chep", DESCARTAVEL: "paletes_descartaveis", QUEBRADO: "paletes_quebrados"}

    filial = models.ForeignKey(Filial, on_delete=models.PROTECT, related_name="movimentos_palete")
    sentido = models.CharField(max_length=3, choices=SENTIDOS)
    tipo = models.CharField(max_length=3, choices=TIPOS)
    quantidade = models.PositiveIntegerField()
    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT, null=True, blank=True, related_name="movimentos_palete")
    ordem = models.ForeignKey(OrdemRecebimento, on_delete=models.PROTECT, null=True, blank=True, related_name="movimentos_palete")
    motivo = models.CharField(max_length=120, blank=True)
    documento = models.CharField("documento", max_length=60, blank=True, help_text="Ex.: vale-palete, NF de devolução, placa")
    data = models.DateTimeField(default=timezone.now)
    usuario = models.ForeignKey(Usuario, on_delete=models.PROTECT, related_name="+")

    class Meta:
        verbose_name = "movimento de palete"
        verbose_name_plural = "movimentos de palete"
        ordering = ["-data", "-id"]

    @property
    def sinal(self):
        return self.quantidade if self.sentido == self.ENTRADA else -self.quantidade


class OcorrenciaSSW(models.Model):
    """Ocorrência de falta ou avaria de uma NF-e no recebimento, enviada ao SSW pela WebAPI."""

    PENDENTE = "PEN"
    ENVIADA = "ENV"
    ERRO = "ERR"
    STATUS = [(PENDENTE, "Pendente"), (ENVIADA, "Enviada"), (ERRO, "Erro no envio")]

    ordem = models.ForeignKey(OrdemRecebimento, on_delete=models.PROTECT, related_name="ocorrencias_ssw")
    nota = models.ForeignKey(NotaFiscal, on_delete=models.PROTECT, related_name="ocorrencias_ssw")
    tipo = models.CharField(max_length=3, choices=Divergencia.TIPOS)
    codigo_ssw = models.PositiveSmallIntegerField("código SSW")
    descricao = models.CharField("descrição", max_length=60)
    complemento = models.CharField(max_length=500, blank=True)
    status = models.CharField(max_length=3, choices=STATUS, default=PENDENTE)
    protocolo = models.CharField(max_length=40, blank=True)
    resposta = models.CharField(max_length=500, blank=True)
    criada_em = models.DateTimeField(default=timezone.now)
    enviada_em = models.DateTimeField(null=True, blank=True)
    enviada_por = models.ForeignKey(Usuario, on_delete=models.PROTECT, null=True, blank=True, related_name="+")

    class Meta:
        verbose_name = "ocorrência SSW"
        verbose_name_plural = "ocorrências SSW"
        ordering = ["nota__numero", "tipo"]
        unique_together = [("ordem", "nota", "tipo")]


class Evento(models.Model):
    """Exceções e marcos: quem, quando, motivo. Nunca apagado."""

    tipo = models.CharField(max_length=40)
    descricao = models.CharField("descrição", max_length=250)
    motivo = models.CharField(max_length=200, blank=True)
    usuario = models.ForeignKey(Usuario, on_delete=models.PROTECT, related_name="eventos")
    supervisor = models.ForeignKey(Usuario, on_delete=models.PROTECT, null=True, blank=True, related_name="autorizacoes")
    volume = models.ForeignKey(Volume, on_delete=models.PROTECT, null=True, blank=True, related_name="eventos")
    nota = models.ForeignKey(NotaFiscal, on_delete=models.PROTECT, null=True, blank=True, related_name="eventos")
    ordem = models.ForeignKey(OrdemRecebimento, on_delete=models.PROTECT, null=True, blank=True, related_name="eventos")
    carga = models.ForeignKey(Carga, on_delete=models.PROTECT, null=True, blank=True, related_name="eventos")
    criado_em = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-criado_em"]


def proximo_codigo(model, prefixo):
    """Gera códigos sequenciais legíveis: OR-0001, CG-0001, CI-0001."""
    ultimo = model.objects.filter(codigo__startswith=prefixo + "-").order_by("-id").first()
    n = 1
    if ultimo:
        try:
            n = int(ultimo.codigo.rsplit("-", 1)[1]) + 1
        except ValueError:
            n = model.objects.count() + 1
    return f"{prefixo}-{n:04d}"
