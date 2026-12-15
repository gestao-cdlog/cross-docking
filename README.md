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
Armazenar (guarda a caixa numa posição palete ou no staging da rota) e Carregamento (mostra onde pegar cada produto; saída com falta só com login do supervisor).

**Endereçamento (posições palete)**
- Web > Endereços: gera as posições em lote informando faixas de rua, prédio, nível e posição. Formato `RR-PP-N-P` (ex.: `01-02-1-1` = rua 1, prédio 2, nível 1, posição 1).
- Etiquetas: Zebra 100 × 50 mm (padrão da CDLog), enviadas direto para a Zebra cadastrada na doca (IP, porta 9100), ou baixadas em arquivo ZPL. A folha A4 (3 × 8) fica como alternativa. Também imprime as etiquetas dos stagings das rotas.
- Recebimento: o operador bipa a posição e depois as caixas que colocou nela (tela Armazenar). Qualquer caixa pode ir para qualquer posição, menos caixa com avaria.
- Expedição: o coletor mostra "Onde pegar" com a posição de cada produto da carga, em ordem de endereço, e a web imprime o Mapa de separação da carga. Consulta e Rastrear mostram o que tem em cada posição.

**Controle de Recebimento (documento para o cliente)**
- Recebimentos > ordem > aba **Controle de recebimento**: o mesmo modelo do papel da CDLog. Vem preenchido com chegada, descarga, cliente, origem (cidade do emitente no XML), transportadora (XML), motorista, placa, peso, valor, volumes, quantidade de NF-e e as ocorrências. O supervisor completa veículo, placa da carreta, transporte, cubagem, lacre, data de saída, paletes (PBR, CHEP, descartável, quebrados) e os lançamentos (KPI, controle de paletes).
- **Tempo de descarga:** vem do coletor. Início = primeira caixa bipada, fim = última caixa bipada (hora do coletor, vale também para leitura feita sem rede). O supervisor pode corrigir. O coletor mostra a descarga no resumo ao finalizar.
- **Ocorrências:** faltas, sobras e avarias da conferência, uma linha por nota e produto (código, produto, quantidade, nota, motivo). Falta liberada para nova bipagem não conta.
- **E-mail:** botão "Enviar por e-mail" manda o PDF para os e-mails de ocorrência do cliente (Cadastros > Clientes), com o resumo da ocorrência no corpo. O envio fica marcado em "Enviado e-mail".
- **SSW:** botão "Enviar ocorrências ao SSW" manda uma ocorrência por nota pela WebAPI de Recepção de Ocorrências: falta = 41, avaria = 53 (códigos da CDLog no SSW, ajustáveis no `.env`). Guarda protocolo ou erro de cada nota e reenvia só o que falhou. Usa o mesmo cadastro da WebAPI do bot de Ocorrências do sistema Gestão CDLog (`SSW_API_USUARIO`, `SSW_API_SENHA`, `SSW_API_DOMINIO`, `SSW_API_CNPJ`).

**Estoque de paletes**
- No Controle de Recebimento o supervisor marca se a carga é **paletizada** ou **batida** (obrigatório). Paletizada abre as quantidades (PBR, CHEP, descartável, quebrados) e exige ao menos um palete.
- Ao salvar, os paletes entram sozinhos no estoque (menu **Paletes**), no nome do cliente; corrigir o controle refaz a entrada.
- Na tela Paletes: saldo por tipo e por cliente, saídas (devolução ao cliente, troca com a transportadora, uso na expedição, descarte) e ajustes, com Excel. Saída maior que o saldo é bloqueada.

**Regras principais**
- Cada bipagem grava volume, usuário, equipe, local, data e hora. Nada é apagado.
- **O operador bipa o código de barras da caixa, que vem no XML da nota** (`cEAN` do item, EAN-13; `cEANTrib` e `cProd` também são aceitos). Na importação, cada unidade inteira de `qCom` (uCom CX ou FD) vira uma caixa, e cada leitura conta a próxima caixa com aquele código. Se várias notas da ordem têm o mesmo produto, a leitura vai para a próxima nota que ainda tem caixa pendente. No staging, a caixa vai para a nota da rota daquele staging.
- Frações (ex.: 0,25 CX de bonificação) vão juntas numa **caixa mista**, bipada pelo código de qualquer item fracionado dela ou pela chave da NF-e.
- Nota com item sem código de barras (ex.: venda em KG ou UN) usa os volumes do transporte (`qVol`) e é bipada pela chave da NF-e ou pela etiqueta que a CDLog imprime ("Sem etiqueta"). A importação avisa quais notas caíram nessa regra.
- Conferido com 193 XML reais (carga 142048, Ninfa): 3.345 caixas, exatamente o total de `qVol`; 44 notas têm caixa mista e 2 caem na regra da chave.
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

### E-mail e SSW no Mac

Crie um arquivo chamado `.env` na pasta do sistema (a mesma do `manage.py`) com as linhas abaixo e reinicie o `runserver`. Esse arquivo não vai para o GitHub.

```
EMAIL_HOST=smtp.umbler.com
EMAIL_PORT=587
EMAIL_HOST_USER=seu-email@cdlog.log.br
EMAIL_HOST_PASSWORD=senha-do-email
DEFAULT_FROM_EMAIL=CDLog Logística <seu-email@cdlog.log.br>

SSW_API_DOMINIO=CDL
SSW_API_CNPJ=28612105000110
SSW_API_USUARIO=usuario-da-api-do-bot-de-ocorrencias
SSW_API_SENHA=senha-da-api-do-bot-de-ocorrencias
```

Usuário e senha do SSW são os mesmos do bot de Ocorrências do sistema Gestão CDLog. Sem as linhas de e-mail, o e-mail não sai: aparece só no Terminal.

## Colocar em produção

1. Servidor Linux com Docker (uma VPS pequena de 2 GB de RAM basta para começar).
2. `cp .env.example .env` e preencha `SECRET_KEY`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS` e as senhas, o SMTP do e-mail (`EMAIL_*`) e o acesso à API do SSW (`SSW_API_*`, os mesmos do sistema Gestão CDLog). Sem `EMAIL_HOST` o e-mail só sai no log.
3. `docker compose up -d --build`
4. `docker compose exec web python manage.py configurar_cdlog --filial "CD Log Biguaçu" --docas 8 --login SEU_LOGIN --senha SUA_SENHA`
   (cria a filial, as 4 equipes de turno, as docas e o primeiro supervisor).
5. Coloque HTTPS na frente (Caddy ou Nginx com Let's Encrypt). O coletor precisa de HTTPS para funcionar sem rede e para a câmera da avaria.
6. Cadastre rotas (cidades e código do staging), clientes (prazo de saída), veículos, motoristas e usuários em **Cadastros**.

**Coletor:** no Chrome do coletor, abra `https://SEU-ENDERECO/coletor/`, entre e use "Adicionar à tela inicial".
Configure o leitor (DataWedge na Zebra, Scanner Settings na Honeywell) em modo teclado com **Enter** no fim da leitura.

**Câmera do celular:** ao lado de cada campo de bipagem (Recebimento, Carregamento, Staging e Consulta) há um botão de câmera. A câmera fica aberta no topo da tela e cada código lido é enviado como uma bipagem; depois de cada leitura ela espera 1,2 s para não contar a mesma caixa duas vezes. No Android usa o leitor nativo do Chrome; no iPhone carrega a biblioteca ZXing (Apache-2.0, em `operacao/static/coletor/vendor/`). **A câmera só funciona em HTTPS** (ou em `localhost`).

Para testar a câmera com o sistema rodando no seu computador (http, rede local):
- **Android (Chrome):** abra `chrome://flags/#unsafely-treat-insecure-origin-as-secure`, coloque o endereço do computador (ex.: `http://192.168.1.103:8000`), ative e reinicie o Chrome.
- **iPhone ou qualquer celular:** crie um endereço HTTPS temporário com o Cloudflare Tunnel: `brew install cloudflared` e `cloudflared tunnel --url http://localhost:8000`. Ele mostra um endereço `https://...trycloudflare.com`. Rode o sistema com `CSRF_TRUSTED_ORIGINS=https://*.trycloudflare.com python manage.py runserver 0.0.0.0:8000` e abra no celular o endereço que o tunnel mostrou, terminando em `/coletor/`.

**Impressora de etiquetas:** para "Sem etiqueta", informe o IP da Zebra no cadastro da doca (porta 9100, ZPL).

## Pontos a confirmar com a operação

- Formato do endereço `RR-PP-N-P` e etiqueta Zebra 100 × 50 mm: confirmados pelo Claudinei.

- Os XML conferidos são todos de um cliente (Ninfa). Cliente que fature em unidade (UN) com código de barras teria uma "caixa" por unidade; vale conferir um XML de cada cliente novo.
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
