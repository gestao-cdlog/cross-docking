# Cross docking CDLog

Sistema de cross docking da CDLog Logística: controla a entrada e a saída de cada volume com bipagem no coletor.
Segue a [especificação funcional](https://claude.ai/artifact/R12z88tQUAdPFirqizHsr1) e o
[protótipo de telas](https://claude.ai/artifact/4qaVjpupnLow6SGAcurRb4), com o TP Manager como referência.

Fluxo: **Importar NF-e (Ciclo) → Recebimento (bipagem) → Staging por rota → Carga → Carregamento (bipagem) → Expedição + arquivo SSW**.

## Por que esta stack

| Escolha | Motivo |
| --- | --- |
| **Django (Python)**, um único sistema | Login, banco, telas, Excel e API no mesmo projeto. Uma pessoa mantém, sem front-end separado. |
| **Telas web renderizadas no servidor** | Sem framework JavaScript para atualizar; funciona em qualquer navegador. |
| **Coletor como app web instalável (PWA)** em `/coletor/` | Roda em qualquer coletor Android com leitor (Zebra, Honeywell, Datalogic) no Chrome, com o leitor em modo teclado. Não precisa publicar APK nem atualizar aparelho por aparelho: atualizou o servidor, todos os coletores atualizam. Pode ser "instalado" na tela inicial. |
| **PostgreSQL** em produção, SQLite para testar | Banco padrão de mercado; o SQLite permite rodar no notebook sem instalar nada. |
| **Docker Compose** | Sobe sistema + banco num servidor só com um comando. |

O coletor guarda as leituras quando a rede cai (Wi-Fi do armazém) e envia sozinho quando ela volta.
Na bipagem ele valida localmente contra a lista de volumes baixada da ordem ou carga, então o operador continua vendo verde, amarelo e vermelho mesmo sem rede.

## O que tem

**Web (Supervisor):** Painel, Importar NF-e (XML em lote ou .zip), Recebimentos (chegada, faltas, sobras, resumo para imprimir),
Cargas (montagem por rota com ocupação em kg, liberação, fechamento com lacre, romaneio, arquivo SSW), Pendências (com foto da avaria),
Rastrear volume / NF-e (linha do tempo), Relatórios (5, todos com Excel) e Cadastros (filial, equipes, clientes, transportadoras, veículos, motoristas, docas, rotas e staging, usuários).

**Coletor (Operador):** Login, Menu com Consulta, Recebimento (contador lidos/esperados, Avaria com foto, Sem etiqueta, Desfazer, Finalizar),
Staging (bloqueia staging errado) e Carregamento (saída com falta só com login do supervisor).

**Regras principais**
- Cada bipagem grava volume, usuário, equipe, local, data e hora. Nada é apagado.
- O volume é bipado pela etiqueta (`chave-001`) ou pela chave da NF-e (44 dígitos, sozinha ou dentro da etiqueta do cliente). Pela chave, cada leitura conta o próximo volume da nota.
- Só entra em carga a nota com a ordem concluída, todos os volumes recebidos e sem pendência.
- Produtividade: conta na equipe cadastrada no usuário e no dia em que o turno começou (o 3º turno, 22h–7h, conta no dia em que entrou).

## Rodar no computador (teste)

```bash
python -m venv .venv && source .venv/bin/activate   # no Windows: .venv\Scripts\activate
pip install -r requirements.txt
python manage.py migrate
python manage.py dados_demo      # base de demonstração com notas fictícias
python manage.py runserver
```

Abra http://localhost:8000. Logins da demonstração: `supervisor` e `operador1` a `operador4`, senha `cdlog123`.
O coletor fica em http://localhost:8000/coletor/ (no celular, use o IP do computador na mesma rede).

Testes automáticos: `python manage.py test operacao`.

## Colocar em produção

1. Servidor Linux com Docker (uma VPS pequena de 2 GB de RAM basta para começar).
2. `cp .env.example .env` e preencha `SECRET_KEY`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS` e as senhas.
3. `docker compose up -d --build`
4. `docker compose exec web python manage.py configurar_cdlog --filial "CD Log Biguaçu" --docas 8 --login SEU_LOGIN --senha SUA_SENHA`
   (cria a filial, as 4 equipes de turno, as docas e o primeiro supervisor).
5. Coloque HTTPS na frente (Caddy ou Nginx com Let's Encrypt). O coletor precisa de HTTPS para funcionar sem rede e para a câmera da avaria.
6. Cadastre rotas (cidades e código do staging), clientes (prazo de saída), veículos, motoristas e usuários em **Cadastros**.

**Coletor:** no Chrome do coletor, abra `https://SEU-ENDERECO/coletor/`, entre e use "Adicionar à tela inicial".
Configure o leitor (DataWedge na Zebra, Scanner Settings na Honeywell) em modo teclado com **Enter** no fim da leitura.

**Impressora de etiquetas:** para "Sem etiqueta", informe o IP da Zebra no cadastro da doca (porta 9100, ZPL).

## Pontos a confirmar com a operação

- **Layout de importação do SSW.** Hoje a carga expedida gera um CSV (chave, nota, destinatário, volumes, peso, placa, lacre) e um ZIP com os XML. Ajustamos o CSV ao layout exato do SSW quando ele for confirmado (`operacao/ssw.py`).
- **Etiqueta dos clientes.** Se a etiqueta do cliente não traz a chave da NF-e, o volume deve ser bipado pela chave do DANFE ou etiquetado pela CDLog. Dá para cadastrar regras por cliente depois.
- Cliente novo que aparece na importação é cadastrado com prazo de saída de 2 dias; confira em Cadastros.

## Estrutura

```
config/            configurações (variáveis de ambiente)
operacao/models.py modelo de dados
operacao/servicos.py  regras de negócio (todas as telas chamam daqui)
operacao/nfe.py    leitura do XML da NF-e
operacao/views.py  telas do web       operacao/api.py   API do coletor
operacao/relatorios.py  5 relatórios  operacao/ssw.py   arquivo para o SSW
operacao/static/coletor/  app do coletor (HTML, JS, CSS, service worker)
```
