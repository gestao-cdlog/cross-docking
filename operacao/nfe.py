"""Leitura do XML da NF-e (modelo 55) para o que o cross docking precisa."""
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree

NS = "{http://www.portalfiscal.inf.br/nfe}"


class XmlInvalido(ValueError):
    pass


@dataclass
class ItemNFe:
    codigo_produto: str
    descricao: str
    ean: str
    ean_trib: str
    quantidade: Decimal
    unidade: str


@dataclass
class DadosNFe:
    chave: str
    numero: str
    serie: str
    emissao: date | None
    emitente_cnpj: str
    emitente_nome: str
    destinatario: str
    destinatario_doc: str
    cidade: str
    uf: str
    qtd_volumes: int
    peso_kg: Decimal
    valor: Decimal
    xml: str
    itens: list = field(default_factory=list)


def _txt(no, caminho):
    if no is None:
        return ""
    achado = no.find("/".join(NS + parte for parte in caminho.split("/")))
    return (achado.text or "").strip() if achado is not None else ""


def _dec(valor):
    try:
        return Decimal(valor or "0")
    except InvalidOperation:
        return Decimal("0")


def _gtin(valor):
    """Código de barras válido do item ('SEM GTIN' e vazio viram '')."""
    valor = (valor or "").strip()
    return valor if valor.isdigit() else ""


def ler_nfe(conteudo: bytes) -> DadosNFe:
    try:
        raiz = ElementTree.fromstring(conteudo)
    except ElementTree.ParseError as erro:
        raise XmlInvalido(f"XML malformado: {erro}") from erro

    inf = raiz.find(f".//{NS}infNFe")
    if inf is None:
        raise XmlInvalido("não é um XML de NF-e (infNFe não encontrado)")

    chave = (inf.get("Id") or "").removeprefix("NFe")
    if len(chave) != 44:
        chave = _txt(raiz.find(f".//{NS}infProt"), "chNFe")
    if len(chave) != 44 or not chave.isdigit():
        raise XmlInvalido("chave de acesso não encontrada")

    ide = inf.find(f"{NS}ide")
    emit = inf.find(f"{NS}emit")
    dest = inf.find(f"{NS}dest")
    ender = dest.find(f"{NS}enderDest") if dest is not None else None

    emissao = None
    dh = _txt(ide, "dhEmi") or _txt(ide, "dEmi")
    if len(dh) >= 10:
        try:
            emissao = date.fromisoformat(dh[:10])
        except ValueError:
            emissao = None

    volumes, peso = 0, Decimal("0")
    for vol in inf.findall(f"{NS}transp/{NS}vol"):
        try:
            volumes += int(float(_txt(vol, "qVol") or 0))
        except ValueError:
            pass
        peso += _dec(_txt(vol, "pesoB") or _txt(vol, "pesoL"))

    itens = []
    for det in inf.findall(f"{NS}det"):
        prod = det.find(f"{NS}prod")
        itens.append(ItemNFe(
            codigo_produto=_txt(prod, "cProd"),
            descricao=_txt(prod, "xProd"),
            ean=_gtin(_txt(prod, "cEAN")),
            ean_trib=_gtin(_txt(prod, "cEANTrib")),
            quantidade=_dec(_txt(prod, "qCom")),
            unidade=_txt(prod, "uCom"),
        ))

    return DadosNFe(
        chave=chave,
        numero=_txt(ide, "nNF"),
        serie=_txt(ide, "serie"),
        emissao=emissao,
        emitente_cnpj=_txt(emit, "CNPJ") or _txt(emit, "CPF"),
        emitente_nome=_txt(emit, "xNome"),
        destinatario=_txt(dest, "xNome"),
        destinatario_doc=_txt(dest, "CNPJ") or _txt(dest, "CPF"),
        cidade=_txt(ender, "xMun"),
        uf=_txt(ender, "UF"),
        qtd_volumes=max(volumes, 1),
        peso_kg=peso,
        valor=_dec(_txt(inf.find(f"{NS}total"), "ICMSTot/vNF")),
        xml=conteudo.decode("utf-8", errors="replace"),
        itens=itens,
    )


def dados_complementares(xml):
    """Origem (cidade/UF do emitente) e transportadora do XML guardado da nota."""
    try:
        raiz = ElementTree.fromstring(xml.encode("utf-8") if isinstance(xml, str) else xml)
    except (ElementTree.ParseError, AttributeError):
        return {"origem": "", "transportadora": ""}
    inf = raiz.find(f".//{NS}infNFe")
    emit = inf.find(f"{NS}emit") if inf is not None else None
    cidade, uf = _txt(emit, "enderEmit/xMun"), _txt(emit, "enderEmit/UF")
    transporta = inf.find(f"{NS}transp/{NS}transporta") if inf is not None else None
    return {"origem": f"{cidade}/{uf}" if cidade else uf, "transportadora": _txt(transporta, "xNome")}
