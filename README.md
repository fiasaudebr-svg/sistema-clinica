# Sistema da Clínica

Substituto próprio para o Konsist Med (Atendimento + Faturamento), feito em Python/Django.

## O que já funciona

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
5. Simule os lembretes: `python manage.py enviar_lembretes --simular` (com o ambiente ativado).

### Comandos úteis (com o ambiente ativado: `.venv\Scripts\activate` no Windows, `source .venv/bin/activate` no Mac/Linux)
| Comando | Para quê |
|---|---|
| `python manage.py test clinica` | Confere se nada quebrou depois de mexer (33 testes) |
| `python manage.py enviar_lembretes --simular` | Mostra quem receberia o lembrete do WhatsApp |
| `python manage.py backup` | Cópia do banco + documentos em `backups/` |
| `python manage.py configurar_grupos` | Cria/atualiza os grupos Recepção, Profissional, Faturamento |
| `python manage.py createsuperuser` | Cria um administrador |

## Onde fica cada coisa

| Arquivo | O que tem |
|---|---|
| `clinica/models.py` | As tabelas: pacientes, profissionais, agenda, evolução, guias, lotes |
| `clinica/servicos.py` | As regras: horários livres, agendar, confirmar, finalizar evolução, gerar XML |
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
- Para os lembretes, crie um "worker" com o comando `python manage.py enviar_lembretes --repetir 15`.

**Antes de abrir para pacientes**
- Rode `python manage.py check --deploy` com o `.env` de produção (não deve mostrar erros).
- Crie um usuário para cada pessoa e coloque no grupo certo (admin → Usuários). Não use os usuários de teste.
- Não rode `dados_exemplo` em produção.

**WhatsApp automático**
1. Crie uma conta no Meta for Developers e um app com WhatsApp Business (número próprio da clínica).
2. Crie e aprove um modelo de mensagem (categoria *Utilidade*) com 4 variáveis, por exemplo:
   *"Olá, {{1}}! Seu atendimento com {{2}} está marcado para {{3}}. Confirme ou cancele: {{4}}"*
3. Preencha no `.env`: `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_TEMPLATE`.
4. Teste com `python manage.py enviar_lembretes --simular` e depois sem `--simular`.

## Ideias para depois

1. Importar o demonstrativo de pagamento direto no XML TISS (hoje é CSV ou manual)
2. Recurso de glosa: gerar o XML de recurso a partir das guias glosadas
3. Assinatura digital (ICP-Brasil) da evolução, para dispensar o prontuário em papel
4. Confirmação por resposta no WhatsApp (botões "Confirmo"/"Cancelar" no próprio WhatsApp)
