"""Envio de ocorrências ao SSW pela WebAPI.

Documentação: https://ssw.inf.br/ajuda/webapiOcorParceiro.html (recepção de ocorrências)
e https://ssw.inf.br/ajuda/generateToken.html (token, válido por 6 horas).

Pré-requisito no SSW: cadastrar os programas EDI "SSW2269 - WebAPI de Recepção de
Ocorrências de Parceiro" e "SSW2173 - Autoriza geração do token via WebAPI" para o
CNPJ de SSW_API_CNPJ (já feito para o bot de Ocorrências).

Usa o mesmo cadastro da WebAPI do bot de Ocorrências do sistema Gestão CDLog
(gestao-cdlog-app, app/ssw/ocorrencia_api.py), com as mesmas variáveis de ambiente:
SSW_API_USUARIO, SSW_API_SENHA, SSW_API_DOMINIO (CDL) e SSW_API_CNPJ (CNPJ da CDLog).
Opcionais: SSW_UNIDADE e SSW_URL (padrão: produção).
"""
import json
import unicodedata
import urllib.error
import urllib.request

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

TOKEN_CACHE = "ssw-token"
TOKEN_VALIDADE = 5 * 60 * 60  # o SSW dá 6 h; renova antes


class ErroSSW(Exception):
    pass


def configurado():
    return all([settings.SSW_API_DOMINIO, settings.SSW_API_USUARIO, settings.SSW_API_SENHA, settings.SSW_API_CNPJ])


def _sem_acento(texto):
    """O SSW pede os valores sem acentuação."""
    texto = unicodedata.normalize("NFKD", texto or "")
    return "".join(c for c in texto if not unicodedata.combining(c))


def _post(url, corpo, cabecalhos=None):
    dados = json.dumps(corpo).encode("utf-8")
    req = urllib.request.Request(url, data=dados, method="POST",
                                 headers={"Content-Type": "application/json", **(cabecalhos or {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, _json(resp.read())
    except urllib.error.HTTPError as erro:
        try:
            return erro.code, _json(erro.read())
        except ValueError:
            return erro.code, {}
    except (urllib.error.URLError, TimeoutError, ValueError) as erro:
        raise ErroSSW(f"SSW fora do ar ou sem resposta: {erro}") from erro


def _json(conteudo):
    dados = json.loads(conteudo.decode("utf-8") or "{}")
    if isinstance(dados, list):  # o SSW às vezes devolve uma lista com um objeto
        dados = dados[0] if dados else {}
    return dados if isinstance(dados, dict) else {}


def token(forcar=False):
    if not forcar:
        guardado = cache.get(TOKEN_CACHE)
        if guardado:
            return guardado
    status, resp = _post(f"{settings.SSW_URL}/api/generateToken", {
        "domain": settings.SSW_API_DOMINIO, "username": _sem_acento(settings.SSW_API_USUARIO),
        "password": settings.SSW_API_SENHA, "cnpj_edi": settings.SSW_API_CNPJ, "force": bool(forcar),
    })
    # o SSW escreve "sucess" (sic)
    if status != 200 or not (resp.get("sucess") or resp.get("success")) or not resp.get("token"):
        raise ErroSSW(f"Token do SSW recusado: {resp.get('message') or status}")
    cache.set(TOKEN_CACHE, resp["token"], TOKEN_VALIDADE)
    return resp["token"]


def montar_corpo(oc):
    """Corpo da ocorrência pela NF-e (no recebimento ainda não há CT-e), como faz o bot de Ocorrências."""
    nota = oc.nota
    chave = nota.chave
    momento = timezone.localtime(oc.ordem.fim_conferencia or timezone.now())
    ocorrencia = {
        "dataHoraEvento": momento.strftime("%Y-%m-%dT%H:%M:%S%z")[:-2] + ":" + momento.strftime("%z")[-2:],
        "codigo": oc.codigo_ssw,
        "descricao": _sem_acento(oc.descricao).upper()[:100],
        "complemento": _sem_acento(" ".join(oc.complemento.split()))[:200],
    }
    if settings.SSW_UNIDADE:
        ocorrencia["unidade"] = settings.SSW_UNIDADE
    return {
        "cnpjRemetente": chave[6:20],
        "nf": {"serieNFe": str(int(chave[22:25])), "numeroNFe": int(chave[25:34]), "chaveNFe": chave},
        "cte": {"chaveCTe": ""},
        "ocorrencia": ocorrencia,
    }


def enviar_ocorrencia(oc):
    """Envia uma OcorrenciaSSW e grava o resultado nela (sem salvar). Devolve se deu certo."""
    from .models import OcorrenciaSSW

    if not configurado():
        oc.status = OcorrenciaSSW.ERRO
        oc.resposta = "Integração com o SSW não configurada (SSW_API_USUARIO e SSW_API_SENHA no .env)."
        return False
    try:
        corpo = montar_corpo(oc)
        status, resp = _post(f"{settings.SSW_URL}/api/ocorrenciaParceiro", corpo, {"authorization": token()})
        if status == 401:  # token vencido no SSW antes do nosso cache
            status, resp = _post(f"{settings.SSW_URL}/api/ocorrenciaParceiro", corpo, {"authorization": token(forcar=True)})
    except ErroSSW as erro:
        oc.status = OcorrenciaSSW.ERRO
        oc.resposta = str(erro)[:500]
        return False
    oc.resposta = str(resp.get("descricao") or resp.get("message") or status)[:500]
    if status in (200, 201) and str(resp.get("codigo", status)) in ("200", "201"):
        oc.status = OcorrenciaSSW.ENVIADA
        oc.protocolo = str(resp.get("protocolo") or "")[:40]
        oc.enviada_em = timezone.now()
        return True
    oc.status = OcorrenciaSSW.ERRO
    return False
