"""Arquivo da carga fechada para importar no SSW.

O layout exato de importação do SSW ainda precisa ser confirmado com a CDLog.
Por enquanto há dois formatos:

- ``csv``: uma linha por NF-e, separado por ponto e vírgula, com a chave de
  acesso (o que o SSW usa para localizar a nota) e os dados da carga;
- ``zip``: os XML originais das NF-e da carga, para a importação de XML do SSW.
"""
import csv
import io
import zipfile

from django.utils import timezone


COLUNAS = [
    "carga", "placa", "motorista", "cpf_motorista", "lacre", "saida",
    "chave_nfe", "numero_nfe", "serie", "cnpj_remetente", "destinatario",
    "cnpj_cpf_destinatario", "cidade", "uf", "volumes", "peso_kg", "valor",
]


def arquivo_carga(carga, formato="csv"):
    notas = carga.notas.select_related("ciclo__cliente").order_by("numero")
    if formato == "zip":
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as pacote:
            for nota in notas:
                pacote.writestr(f"{nota.chave}-nfe.xml", nota.xml or "")
        return f"{carga.codigo}-xml.zip", buffer.getvalue(), "application/zip"

    saida = timezone.localtime(carga.expedida_em).strftime("%d/%m/%Y %H:%M") if carga.expedida_em else ""
    texto = io.StringIO()
    escritor = csv.writer(texto, delimiter=";", lineterminator="\r\n")
    escritor.writerow(COLUNAS)
    for nota in notas:
        escritor.writerow([
            carga.codigo, carga.veiculo.placa, carga.motorista.nome, carga.motorista.cpf, carga.lacre, saida,
            nota.chave, nota.numero, nota.serie, nota.ciclo.cliente.cnpj, nota.destinatario,
            nota.destinatario_doc, nota.cidade, nota.uf, nota.qtd_volumes,
            f"{nota.peso_kg:.3f}".replace(".", ","), f"{nota.valor:.2f}".replace(".", ","),
        ])
    return f"{carga.codigo}-ssw.csv", texto.getvalue().encode("latin-1", errors="replace"), "text/csv; charset=latin-1"
