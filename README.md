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
Cargas (montagem por rota com ocupação em kg, liberação, fechamento com lacre, romaneio, arquivo para o SSW com os XML das notas), Pendências (com foto da avaria),
Rastrear volume / NF-e (linha do tempo), Relatórios (5, todos com Excel) e Cadastros (filial, equipes, clientes, transportadoras, veículos, motoristas, docas, rotas e staging, usuários).

**Coletor (Operador):** Login, Menu com Consulta, Recebimento (contador lidos/esperados, Avaria com foto, Sem etiqueta, Desfazer, Finalizar),
Staging (bloqueia staging errado) e Carregamento (saída com falta só com login do supervisor).

**Regras principais**
- Cada bipagem grava volume, usuário, equipe, local, data e hora. Nada é apagado.
- **O operador bipa o código de barras da caixa, que vem no XML da nota** (`cEAN` ou `cEANTrib` de cada item; o `cProd` também é aceito). Na importação, cada item vira tantas caixas quanto a quantidade comercial (`qCom`), e cada leitura conta a próxima caixa com aquele código. Se várias notas da ordem têm o mesmo produto, a leitura vai para a próxima nota que ainda tem caixa pendente. No staging, a caixa vai para a nota da rota daquele staging.
- Nota cujos itens não têm código de barras (ou com quantidade quebrada, como 12,5 kg) usa os volumes do transporte (`qVol`) e é bipada pela chave da NF-e ou pela etiqueta que a CDLog imprime ("Sem etiqueta"). A importação avisa quais notas caíram nessa regra.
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

- **Qual campo do XML é o código da caixa.** Hoje aceita `cEAN`, `cEANTrib` e `cProd`, e conta uma caixa por unidade de `qCom`. Se algum cliente fatura em unidade e não em caixa, a quantidade de caixas precisa vir de outro campo; vale conferir com um XML real.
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
