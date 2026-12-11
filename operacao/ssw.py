"""Arquivo da carga expedida para o SSW.

O SSW importa o XML da NF-e (confirmado pelo Claudinei em 11/12/2026), então o
arquivo é um ZIP com os XML originais das notas da carga.
"""
import io
import zipfile


def arquivo_carga(carga):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as pacote:
        for nota in carga.notas.order_by("numero"):
            pacote.writestr(f"{nota.chave}-nfe.xml", nota.xml or "")
    return f"{carga.codigo}-ssw-xml.zip", buffer.getvalue(), "application/zip"
