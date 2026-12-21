# Sistema da Clínica

Substituto próprio para o Konsist Med (Atendimento + Faturamento), feito em Python/Django.

## O que já funciona

**Visual** — menu lateral com ícones, tema claro e escuro (botão da lua/sol, lembra a escolha), busca rápida com **Ctrl + K** (acha paciente por nome, CPF ou telefone e qualquer tela), tela de entrada nova e páginas do paciente redesenhadas. Funciona no celular (menu recolhível).

**Paciente (sem login)** — `/agendar/`
- Escolhe o profissional, vê os horários livres e marca sozinho
- Preenche o próprio cadastro (CPF validado) e envia documentos: documento com foto, carteirinha, pedido médico
- Aceita o termo de uso de dados (fica registrado data e hora)
- Recebe um link para confirmar ou cancelar depois

**Recepção** — `/recepcao/`
- Agenda do dia, por profissional, com resumo (agendados, confirmados, aguardando, faltas)
- Botão **WhatsApp**: abre a conversa com a mensagem de confirmação já escrita
- Botões **Confirmado**, **Chegou** (baixa), **Faltou**, **Cancelar**
- Ficha do paciente com documentos e histórico
- Marcar paciente que ligou: botão "+ Marcar paciente"

**Profissional** — `/atendimentos/`
- Pacientes do dia; só evolui quem a recepção deu baixa
- Evolução com rascunho e procedimentos realizados; vê as evoluções anteriores do paciente
- Ao finalizar, a evolução fica travada (prontuário) e, se for convênio, **a guia vai sozinha para o faturamento**

**Faturamento** — `/faturamento/`
- Guias pendentes por convênio; editar nº da guia da operadora, senha, carteirinha, procedimentos e valores
- Conferir guia (o sistema avisa o que falta)
- Gerar lote → baixar XML → registrar protocolo do portal

**Cadastros** — `/admin/`
- Profissionais, horários de atendimento, bloqueios (férias), convênios, procedimentos e valor por convênio

**Autorizações e pacotes de sessões** — `/autorizacoes/`
- Cadastre a senha, nº da guia, validade e quantas sessões o convênio liberou
- Cada atendimento finalizado consome uma sessão e a guia já sai com senha e nº da operadora
- Avisos na agenda da recepção e na tela de autorizações: *sem autorização*, *vence em X dias*, *restam X sessões*

**Lembrete automático pelo WhatsApp**
- `python manage.py enviar_lembretes` manda o lembrete 24h antes para quem ainda não confirmou (uma vez só)
- Usa a API oficial do WhatsApp Business (Meta). Sem configurar, roda em modo simulação
- A agenda mostra "lembrete ✓" quando foi enviado

**Retorno do convênio (pagamentos e glosas)** — dentro de cada lote
- Registre quanto foi pago em cada guia; a diferença vira glosa, com motivo
- Ou importe o demonstrativo em CSV (`guia;valor pago;valor glosado;motivo`)

**Relatórios** — `/relatorios/`
- Por profissional: agendamentos, atendidos, faltas e % de faltas, cancelados, marcados online, média por dia
- Por convênio: faturado, recebido, glosado, % de glosa, a receber; motivos de glosa mais comuns
- Botão para baixar em planilha (CSV, abre no Excel)

**Lista de espera** — `/recepcao/espera/`
- O paciente que não achou horário entra na lista pela página de agendamento
- Ao cancelar um horário, a recepção é avisada de quem está esperando e manda a mensagem com um clique

**Automações** — `python manage.py rotinas` (rode a cada 15 min; em produção é o serviço `rotinas`)
Tudo abaixo funciona sozinho. Sem a conta externa configurada, a automação fica em modo
*simulado*: nada é enviado, mas a tela **Mensagens** (`/mensagens/`) mostra o que teria saído.

| Automação | O que faz | Precisa de |
|---|---|---|
| Confirmação pelo WhatsApp | Lembrete com botões *Confirmo* / *Preciso remarcar*; a resposta muda a agenda sozinha. "SIM" também confirma; "SAIR" bloqueia mensagens | WhatsApp Business (Meta) + webhook |
| Vaga para a lista de espera | Ao cancelar (recepção, paciente ou WhatsApp), o 1º da lista recebe a vaga | WhatsApp Business |
| Depois de falta | Mensagem com link para remarcar | WhatsApp Business |
| Autorização acabando | Avisa o paciente para trazer novo pedido médico | WhatsApp Business |
| Pesquisa de satisfação | 3h depois do atendimento, nota 0–10 + comentário; NPS nos relatórios | WhatsApp Business |
| Aniversário e "sentimos sua falta" | Só para quem marcou que aceita mensagens; reativação no máx. 1x a cada 6 meses | WhatsApp Business |
| Relatório mensal | No dia 1º, e-mail com os números do mês e a planilha anexada | Servidor de e-mail (SMTP) |
| Leitura de documentos com IA | Lê pedido médico / carteirinha enviados pelo paciente (CID, sessões, médico, validade). A recepção confere e aplica com um clique | Chave da Anthropic |
| Notas fiscais | Emite a NFS-e quando o Pix é pago | Asaas |

**Pix e cobrança particular** — botão *Cobrar* na agenda, `/cobrancas/`
- Gera Pix (QR code + copia e cola) e baixa sozinho quando o paciente paga; botão para mandar no WhatsApp
- Sem Asaas: registre o recebimento manualmente (Pix, dinheiro, cartão)
- Opcional: pedir o Pix já no agendamento online (`COBRAR_PARTICULAR_ONLINE=1`)

**Faturamento mais automático**
- *Enviar pelo webservice* no lote, quando o convênio tem webservice TISS cadastrado (Cadastros → Convênios)
- Importa o **XML do demonstrativo** de análise de conta: pago, glosa e motivo de cada guia
- **Glosas** (`/faturamento/glosas/`): escreva a justificativa, marque as guias e gere o XML do recurso
- **Pedido de autorização** (`/solicitacoes/`): gera o XML de solicitação, envia pelo webservice ou registra
  a resposta do portal; quando autorizada, a autorização com senha e sessões é criada sozinha

**Evolução mais rápida** — tela *Evoluir*
- Modelos de texto por especialidade (Cadastros → Modelos de evolução)
- 🎤 Ditar: fala e o texto aparece (Chrome/Edge, usa o microfone do navegador)
- ✨ Organizar com IA: transforma o ditado em evolução técnica e lista o que faltou. O profissional sempre revisa
- **Assinatura digital ICP-Brasil**: cadastre o certificado A1 (.pfx) do profissional em Cadastros → Profissionais.
  Ao finalizar, ele digita a senha e a evolução é assinada (dá para conferir em validar.iti.gov.br)

**Painel de chamada** — `/painel/` numa TV da sala de espera
- O profissional clica *Chamar no painel*; aparece "Maria E. · Sala 2" e o nome é falado (clique *Ativar som* uma vez)
- Só primeiro nome + inicial, por privacidade

**Trazer os dados do sistema anterior** — menu *Importar* (só administrador) ou `python manage.py importar_backup`
- Aceita planilhas `.xlsx` (uma por assunto ou uma com várias abas), `.csv` e `.zip` com tudo junto
- Pacientes, profissionais, convênios, procedimentos/valores, autorizações, agenda, prontuário (evoluções),
  guias (com pago/glosa) e documentos (`documentos/<código ou CPF do paciente>/arquivo.pdf` dentro do .zip)
- Reconhece sozinho o tipo de cada planilha e as colunas, mesmo com nomes diferentes ("Dt. Nasc.", "Nº Guia"...)
- **Sempre simula primeiro**: mostra o que vai criar, as colunas entendidas e as linhas com problema
- Pode repetir: o que já existe é atualizado, não duplicado. Exemplos fictícios em `exemplos/importacao/`
- Pacientes sem CPF são aceitos; quando marcarem online com CPF, o cadastro antigo é completado

**Backup do Konsist (.gbk)** — envie o arquivo no menu *Importar*, ou `python manage.py converter_gbk C:\caminho\backup.gbk`
- Precisa do Firebird no computador (o do Konsist já tem; em outro, instale o Firebird 5). Usuário padrão SYSDBA/masterkey (`--usuario`/`--senha`)
- O conversor descobre as tabelas de pacientes, agenda, prontuário e faturamento; `--tabela pacientes=NOME` corrige uma escolha
- Gera `konsist_convertido/estrutura.txt` (só nomes de tabelas e colunas, **sem dados de pacientes**) e as planilhas em `tabelas/` (estas **têm** dados de pacientes: guarde com cuidado)
- Simula primeiro; `--confirmar` grava

**Painel de gestão** — menu *Gestão* (administrador, ou quem estiver no grupo *Gestão*, que só vê e não altera nada)
- Atendimentos, comparecimento, ocupação da agenda, pacientes novos, satisfação (NPS), produção, recebido, ticket médio, glosa, a receber e prazo de recebimento
- Comparação com o período anterior de mesmo tamanho; gráficos dos últimos 12 meses; quebras por profissional e por convênio; mapa de dia × hora; motivos de glosa
- Cada número tem a definição escrita na própria tela (*Como cada número é calculado*); tudo sai em planilha CSV

**Backup** — `python manage.py backup`
- Banco + documentos num único arquivo, criptografado se `BACKUP_CHAVE` estiver no `.env`

## Como rodar no seu computador (teste antes de publicar)

1. **Instale o Python 3.12 ou mais novo:** https://www.python.org/downloads/
   - No Windows, na primeira tela do instalador marque **"Add Python to PATH"**.
2. Descompacte a pasta do sistema em um lugar fácil (ex.: Documentos).
3. Dê dois cliques no arquivo:
   - **Windows:** `iniciar-windows.bat`
   - **Mac:** `iniciar-mac.command` (na primeira vez: botão direito → Abrir → Abrir, porque o Mac bloqueia arquivos baixados)
   - **Linux:** `./iniciar.sh` no terminal
4. Na primeira vez ele instala tudo sozinho (alguns minutos) e cria dados de demonstração.
   Depois o navegador abre em http://localhost:8000/entrar/
5. Usuários de teste (senha `clinica123`): `admin`, `recepcao`, `faturamento`, `ana.fisio`, `bruno.psi`
6. A página que o paciente vê é http://localhost:8000/agendar/
7. Para parar, feche a janela preta. Para abrir de novo, dois cliques no mesmo arquivo.
8. Quer começar do zero? Apague o arquivo `db.sqlite3` e abra de novo.

### Roteiro para testar tudo
1. Como **paciente** (aba anônima): marque um horário em `/agendar/` e entre na lista de espera de alguém.
2. Como **recepcao**: veja a agenda, os avisos de autorização (senha, sessões, vencimento), clique em
   *Chegou*; cancele um horário e veja o aviso da lista de espera; abra *Autorizações* e *Lista de espera*.
3. Como **ana.fisio**: evolua o paciente que chegou e finalize. A guia vai sozinha para o faturamento,
   já com a senha da autorização.
4. Como **faturamento**: confira a guia, gere o lote, baixe o XML, marque como enviado, registre
   quanto o convênio pagou (o que faltar vira glosa) e veja *Relatórios*.
5. Rode as automações: `python manage.py rotinas` e abra **Mensagens** para ver o que seria enviado.
6. Como **ana.fisio**: clique *Chamar no painel* e veja o `/painel/` em outra aba; escolha um modelo na evolução.
7. Como **recepcao**: num atendimento particular clique *Cobrar*; abra *Solicitações* e crie um pedido de autorização.
8. Como **faturamento**: registre um pagamento menor que o valor (vira glosa) e gere o recurso em *Glosas*.
9. Como **admin**: abra *Gestão* e troque o período e os filtros; em *Importar* envie os arquivos de `exemplos/importacao/` (ou o seu .gbk) e veja a simulação.

### Comandos úteis (com o ambiente ativado: `.venv\Scripts\activate` no Windows, `source .venv/bin/activate` no Mac/Linux)
| Comando | Para quê |
|---|---|
| `python manage.py test clinica` | Confere se nada quebrou depois de mexer (128 testes) |
| `python manage.py importar_backup pasta/` | Simula a importação do sistema anterior (`--confirmar` grava) |
| `python manage.py converter_gbk backup.gbk` | Lê o backup do Konsist e simula (`--confirmar` grava) |
| `python manage.py rotinas` | Roda todas as automações uma vez (`--repetir 15` fica rodando) |
| `python manage.py enviar_lembretes --simular` | Mostra quem receberia o lembrete do WhatsApp |
| `python manage.py backup` | Cópia do banco + documentos em `backups/` |
| `python manage.py configurar_grupos` | Cria/atualiza os grupos Recepção, Profissional, Faturamento e Gestão |
| `python manage.py createsuperuser` | Cria um administrador |

## Onde fica cada coisa

| Arquivo | O que tem |
|---|---|
| `clinica/models.py` | As tabelas: pacientes, profissionais, agenda, evolução, guias, lotes |
| `clinica/servicos.py` | As regras: horários livres, agendar, confirmar, finalizar evolução, gerar XML |
| `clinica/automacoes.py` | Tudo o que roda sozinho (mensagens, respostas do WhatsApp, rotinas) |
| `clinica/integracoes/` | Conexões externas: WhatsApp, IA, webservice TISS, Asaas (Pix/NFS-e), assinatura ICP-Brasil |
| `clinica/views.py` | As telas (o que acontece em cada endereço) |
| `clinica/templates/clinica/` | O HTML das telas |
| `clinica/static/clinica/estilo.css` | Cores e layout |
| `config/settings.py` | Nome, CNPJ, CNES, regras do agendamento online |
| `clinica/tests.py` | Testes automáticos do fluxo completo |
| `clinica/management/commands/` | Comandos: lembretes, backup, grupos, dados de exemplo, validar XML |
| `.env.example` | Todas as configurações (copie para `.env`) |
| `Dockerfile`, `docker-compose.yml`, `Caddyfile` | Publicação em produção |

## ⚠️ Antes de usar com pacientes reais

1. **XML TISS.** O gerador segue a estrutura da mensagem TISS, mas é um ponto de partida.
   - Baixe no site da ANS os arquivos XSD da versão que cada convênio aceita e valide:
     `python manage.py validar_xml <id_do_lote> caminho/tissV4_xx_xx.xsd`
   - Conselho profissional e UF vão como **códigos das tabelas de domínio TISS**, não como texto. Ajuste em `servicos.gerar_xml_lote`.
   - Confirme a regra do hash no Componente de Comunicação da versão usada.
   - Gere um lote pelo sistema novo e outro pelo Konsist para o mesmo atendimento e compare.
   - Cadastre os códigos TUSS reais (os do exemplo são fictícios).
2. **LGPD.** Dados de saúde são dados sensíveis. Mínimo: servidor com HTTPS, senhas fortes,
   backup diário criptografado (`python manage.py backup` com `BACKUP_CHAVE`), um usuário por
   pessoa (nunca login compartilhado) e um termo de privacidade revisado por advogado no lugar
   do texto de exemplo (no formulário de agendamento e na lista de espera).
3. **Prontuário eletrônico.** Confira com o conselho de cada profissão as regras de guarda e
   assinatura do prontuário. Para dispensar o papel, normalmente é preciso assinatura digital
   com certificado ICP-Brasil.
4. **Migração do Konsist.** Peça à Konsist a exportação dos seus dados (cadastro de pacientes e
   histórico). Os dados são da clínica. Rode os dois sistemas em paralelo por algumas semanas.

## Testar pela internet (endereço fixo, atualiza sozinho)

O arquivo `render.yaml` publica o sistema no [Render](https://render.com) já com o
**ambiente de teste**, com as **66 agendas reais da clínica** (planilha `AGENDAS.xlsx`,
convertida em `clinica/dados/agendas_vivace.json`): profissionais, especialidades, unidades,
dias, horários, intervalo e quantos pacientes cabem em cada horário. Exemplos:

| Unidade | Especialidade | Agenda |
|---|---|---|
| Águas Claras · Big Center | Fisioterapia | Fisioterapia Ortopédica BC (até 18 pacientes por horário) |
| Águas Claras · Big Center | Clínica Médica e Gastroenterologia | Guilherme Garcia Galeti (login `guilherme`) |
| Vicente Pires | Saúde do Idoso | Saúde do Idoso - Dra. Rachel Soares (login `rachel.soares`) |

**Agendamento pelo WhatsApp.** A mesma marcação, por conversa: unidade → especialidade →
período → profissional → dia → horário → autorização LGPD → CPF → nome e nascimento (cadastro
existente: confere a data de nascimento) → convênio e carteirinha → fotos do documento, da
carteirinha e da guia → confirmação. A guia enviada vai para a autorização automática.
"menu" recomeça, "voltar" desfaz a última escolha, "atendente" chama a recepção.
Teste sem conta da Meta no **simulador**: `/simulador-whatsapp/` (no ambiente de teste, ou no
menu da equipe). Para ligar no WhatsApp de verdade, cadastre no Render `WHATSAPP_TOKEN`,
`WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_VERIFY_TOKEN` e `WHATSAPP_APP_SECRET` e aponte o webhook da
Meta para `/webhooks/whatsapp/`.

**Importar a planilha de agendas** (também no sistema definitivo):

    python manage.py importar_agendas AGENDAS.xlsx            # mostra o que vai ser feito
    python manage.py importar_agendas AGENDAS.xlsx --aplicar  # cadastra

- Cada faixa de horário vai para a unidade onde a agenda realmente atendeu naquele dia
  (aba "Realizado por unidade").
- Agendas com intervalo "A confirmar" e a avaliação interna ficam fora do agendamento online.
- "Procedimentos" vira uma unidade desativada: a recepção marca, o paciente não vê.
- Psicologia (adulto) é só on-line: os horários vão para "Atendimento on-line" (o espaço
  Vivace Kids continua presencial).
- Nº do conselho fica "a preencher"; o que a planilha diz e não tem campo próprio vai em
  **Observações** do profissional. Rodar de novo atualiza, não duplica.

**Recesso e feriados da clínica** (**Cadastros → Recessos e feriados da clínica**): no período
ninguém consegue marcar (site, WhatsApp, recepção), e o paciente vê o aviso com o dia da volta
desde 30 dias antes. A lista mostra quantas consultas já estavam marcadas no período, para
remarcar. Cadastrado: **recesso de fim de ano de 21/12/2026 a 03/01/2027, volta em 04/01/2027**.

**Convênios já cadastrados** (planilha "Orientações de autorização 2026"): 67 convênios, com os
nomes repetidos unificados (ex.: "STF MED", "STF-MED" e "STF" viram **STF-Med**), em quais
especialidades a clínica atende cada um e as regras de autorização (prazo, contrato, tipo de guia,
requisitos, sessões, validade do pedido, códigos, limite semanal, prazo de retorno), em
**Cadastros → Convênios** e **Orientações de autorização**.

- No site e no WhatsApp o paciente só vê os convênios atendidos na especialidade escolhida
  (mais "Particular"). No WhatsApp ele pode **escrever o nome** do convênio ("caixa", "unimed").
- Avisos aparecem na hora da escolha: Bradesco (não atende Nacional Flex), Mediservice (não
  atende Branco), Cassi (não atende Cassi Vida), Unimed VTRP (só carteirinha 0029).
- Convênio cadastrado à mão, sem especialidade marcada, aparece em todas.
- Convênios que só aparecem em abas sem agenda on-line (GEAP, Asete, Ceam Brasil, Ideal Saúde,
  Intermédica) foram descartados; se algum já estiver em uso, é só desativado.
- **As senhas e logins dos portais que estão na planilha NÃO são importados**: a coluna
  "Orientações para autorização" e a aba "Faturamento" nunca são lidas.

    python manage.py importar_convenios ORIENTACOES.xlsx            # mostra o que vai ser feito
    python manage.py importar_convenios ORIENTACOES.xlsx --aplicar  # cadastra

O paciente marca em 6 etapas: unidade → especialidade → profissional → dia no calendário →
horário → dados. Na escolha do profissional ele indica o **período que prefere** (manhã, tarde
ou noite) e vê só quem tem vaga nesse período, com o próximo horário de cada um (documento com foto obrigatório; carteirinha obrigatória no convênio).

1. Crie uma conta grátis no Render entrando com o GitHub.
2. **New → Blueprint**, escolha o repositório deste sistema e clique em **Apply**.
3. Em 5–10 minutos aparece o endereço `https://sistema-clinica-xxxx.onrender.com`.
4. A senha dos usuários fica em **sistema-clinica → Environment → SENHA_TESTE**.
   Usuários: `admin`, `recepcao`, `faturamento`, `gestao`, `guilherme`, `rachel.soares`.

Cada atualização enviada ao GitHub é publicada sozinha: não precisa baixar nada.
Plano gratuito: o site "dorme" após 15 min sem uso (o primeiro acesso leva ~1 min),
o banco gratuito expira em 30 dias e os arquivos enviados somem a cada publicação.
**Só dados fictícios** nesse ambiente. Para pacientes reais, veja a seção abaixo.

**Autorização automática do convênio.** Quando o paciente marca pelo convênio e anexa a guia
ou o pedido médico, o sistema: (1) usa a autorização válida que já existir; senão (2) abre a
solicitação ao convênio (SP/SADT) e, se a operadora tem webservice TISS cadastrado
(Cadastros → Convênios → "webservice: solicitação de procedimento"), envia na hora e grava a
resposta (senha, validade e sessões). Sem webservice, a solicitação fica em **Solicitações**
para envio pelo portal, e a agenda mostra "guia aguardando envio pelo portal do convênio".
A rotina diária tenta de novo o que falhou. No ambiente de teste o **Convênio Teste** usa uma
operadora simulada que autoriza na hora (só com `AMBIENTE_TESTE=1`; em produção é ignorada).

Unidades: cadastre em **Cadastros → Unidades** e escolha a unidade em cada horário do
profissional. O paciente vê a unidade ao marcar, na confirmação e no WhatsApp;
a recepção filtra a agenda por unidade.

## Colocar no ar (produção)

Já está tudo preparado: `Dockerfile`, `docker-compose.yml` (PostgreSQL + HTTPS automático) e `.env.example`.

**Opção A: VPS própria (mais barata, mais controle)**
1. Contrate uma VPS com Ubuntu e instale o Docker.
2. Copie a pasta do sistema para a VPS e crie o `.env` a partir do `.env.example`:
   `DJANGO_DEBUG=0`, `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS=seu.dominio`,
   `DJANGO_CSRF_TRUSTED_ORIGINS=https://seu.dominio`, `CLINICA_URL_PUBLICA=https://seu.dominio`,
   `POSTGRES_PASSWORD`, `BACKUP_CHAVE` e os dados da clínica.
3. Aponte o domínio para o IP da VPS e troque o domínio no `Caddyfile`.
4. `docker compose up -d --build` e depois `docker compose exec web python manage.py createsuperuser`
5. Backup diário (cron da VPS):
   `0 3 * * * cd /caminho && docker compose exec -T web python manage.py backup --manter 30`
   e copie a pasta `backups/` para fora da VPS.

**Opção B: plataforma gerenciada (Railway, Render, DigitalOcean App Platform)**
- Crie um PostgreSQL na plataforma, publique este projeto pelo `Dockerfile` e configure as
  mesmas variáveis do `.env.example` (`DATABASE_URL` vem do banco criado).
- Crie um disco persistente montado em `/dados` (documentos dos pacientes e backups).
- Para as automações, crie um "worker" com o comando `python manage.py rotinas --repetir 15`.

**Antes de abrir para pacientes**
- Rode `python manage.py check --deploy` com o `.env` de produção (não deve mostrar erros).
- Crie um usuário para cada pessoa e coloque no grupo certo (admin → Usuários). Não use os usuários de teste.
- Não rode `dados_exemplo` em produção.

**WhatsApp automático**
1. Crie uma conta no Meta for Developers e um app com WhatsApp Business (número próprio da clínica).
2. Crie e aprove os modelos de mensagem (categoria *Utilidade*). O do lembrete tem 4 variáveis e,
   de preferência, 2 botões de resposta rápida ("Confirmo" e "Preciso remarcar"):
   *"Olá, {{1}}! Seu atendimento com {{2}} está marcado para {{3}}. Confirme ou cancele: {{4}}"*
   Os outros modelos (vaga, falta, autorização, pesquisa, aniversário, reativação) e as variáveis
   de cada um estão descritos no `.env.example`.
3. Preencha no `.env`: `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_TEMPLATE`
   (e `WHATSAPP_TEMPLATE_BOTOES=1` se o modelo tem os botões).
4. Respostas dos pacientes: em WhatsApp → Configuração → Webhook, cadastre
   `https://SEU-DOMINIO/webhooks/whatsapp/`, invente um token e coloque o mesmo em `WHATSAPP_VERIFY_TOKEN`;
   copie a *Chave secreta do aplicativo* para `WHATSAPP_APP_SECRET`; assine o campo `messages`.
5. Teste com `python manage.py enviar_lembretes --simular` e depois `python manage.py rotinas`.

**Pix e nota fiscal (Asaas)**
1. Crie a conta no Asaas (comece pelo *sandbox*), gere a chave de API e coloque em `ASAAS_API_KEY`.
2. Webhook do Asaas: `https://SEU-DOMINIO/webhooks/asaas/`, com um token de autenticação igual a `ASAAS_WEBHOOK_TOKEN`.
3. Para NFS-e: configure a prefeitura dentro do Asaas e ligue `NFSE_AUTOMATICA=1`.
4. Ao terminar os testes, troque `ASAAS_URL` para `https://api.asaas.com/v3` e use a chave de produção.

**Inteligência artificial**
- Crie uma chave em console.anthropic.com → API Keys e coloque em `ANTHROPIC_API_KEY`.
- Os botões *Ler com IA* e *Organizar com IA* aparecem sozinhos. A IA só sugere: a recepção e o profissional conferem.
- Os documentos e o ditado vão para a Anthropic processar: inclua isso no termo de privacidade (LGPD) da clínica.

**Webservice TISS dos convênios**
- Cada operadora informa (no portal do prestador) o endereço do webservice, login e senha.
  Cadastre em Cadastros → Convênios → *Webservice TISS*. Teste primeiro com um lote pequeno:
  cada operadora tem detalhes próprios e pode ser preciso ajuste.

**Assinatura digital**
- Use certificado **A1** (arquivo .pfx) de pessoa física do profissional. O A3 (cartão/token) não funciona num servidor.
- O arquivo do certificado fica na pasta de documentos do servidor; a senha nunca é guardada.

## Ideias para depois

1. Teleconsulta (link de vídeo no agendamento)
2. Aplicativo do paciente com histórico e documentos
3. Integração com a agenda do Google do profissional
