"""Gera XML de NF-e de exemplo (para testes e para a base de demonstração)."""
import random

MODELO = """<?xml version="1.0" encoding="UTF-8"?>
<nfeProc xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00"><NFe><infNFe Id="NFe{chave}" versao="4.00">
<ide><cUF>42</cUF><nNF>{numero}</nNF><serie>1</serie><dhEmi>{data}T08:00:00-03:00</dhEmi></ide>
<emit><CNPJ>{cnpj_emit}</CNPJ><xNome>{emitente}</xNome></emit>
<dest><CNPJ>{cnpj_dest}</CNPJ><xNome>{destinatario}</xNome><enderDest><xMun>{cidade}</xMun><UF>{uf}</UF></enderDest></dest>
<total><ICMSTot><vNF>{valor}</vNF></ICMSTot></total>
<transp><vol><qVol>{volumes}</qVol><pesoB>{peso}</pesoB></vol></transp>
</infNFe></NFe><protNFe><infProt><chNFe>{chave}</chNFe></infProt></protNFe></nfeProc>"""


def chave_falsa(cnpj, numero):
    base = f"4212{12:02d}{cnpj:0>14}55001{int(numero):09d}1{random.randint(10000000, 99999999)}"
    return (base + "0")[:44]


def xml_nfe(numero, emitente="Bella Cosméticos Ltda", cnpj_emit="11222333000181", destinatario="Mercado Central",
            cidade="Florianópolis", uf="SC", volumes=3, peso="45.500", valor="1500.00", data="2026-12-10", chave=None):
    chave = chave or chave_falsa(cnpj_emit, numero)
    return MODELO.format(chave=chave, numero=numero, data=data, cnpj_emit=cnpj_emit, emitente=emitente,
                         cnpj_dest="99888777000166", destinatario=destinatario, cidade=cidade, uf=uf,
                         valor=valor, volumes=volumes, peso=peso).encode("utf-8")
