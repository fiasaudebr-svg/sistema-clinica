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

## Como rodar no seu computador

1. Instale o Python 3.12 ou mais novo (python.org). No Windows, marque "Add Python to PATH".
2. Abra o terminal na pasta do projeto e rode:

```bash
python -m venv .venv
# Windows:  .venv\Scripts\activate
# Mac/Linux: source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py dados_exemplo
python manage.py runserver
```

3. Abra http://localhost:8000/entrar/ — usuários de teste (senha `clinica123`):
   `admin`, `recepcao`, `faturamento`, `ana.fisio`, `bruno.psi`
4. A página do paciente é http://localhost:8000/agendar/
5. Para conferir se nada quebrou depois de mexer: `python manage.py test clinica`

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

## ⚠️ Antes de usar com pacientes reais

1. **XML TISS.** O gerador segue a estrutura da mensagem TISS, mas é um ponto de partida.
   - Baixe no site da ANS os arquivos XSD da versão que cada convênio aceita e valide:
     `python manage.py validar_xml <id_do_lote> caminho/tissV4_xx_xx.xsd`
   - Conselho profissional e UF vão como **códigos das tabelas de domínio TISS**, não como texto. Ajuste em `servicos.gerar_xml_lote`.
   - Confirme a regra do hash no Componente de Comunicação da versão usada.
   - Gere um lote pelo sistema novo e outro pelo Konsist para o mesmo atendimento e compare.
   - Cadastre os códigos TUSS reais (os do exemplo são fictícios).
2. **LGPD.** Dados de saúde são dados sensíveis. Mínimo: servidor com HTTPS, senhas fortes,
   backup diário criptografado, um usuário por pessoa (nunca login compartilhado) e um
   termo de privacidade revisado por advogado no lugar do texto de exemplo.
3. **Prontuário eletrônico.** Confira com o conselho de cada profissão as regras de guarda e
   assinatura do prontuário. Para dispensar o papel, normalmente é preciso assinatura digital
   com certificado ICP-Brasil.
4. **Migração do Konsist.** Peça à Konsist a exportação dos seus dados (cadastro de pacientes e
   histórico). Os dados são da clínica. Rode os dois sistemas em paralelo por algumas semanas.

## Colocar no ar (produção)

- Troque SQLite por PostgreSQL e defina as variáveis: `DJANGO_SECRET_KEY`, `DJANGO_DEBUG=0`,
  `DJANGO_ALLOWED_HOSTS`, `CLINICA_NOME`, `CLINICA_CNPJ`, `CLINICA_CNES`, `CLINICA_TELEFONE`,
  `CLINICA_ENDERECO`, `CLINICA_URL_PUBLICA`
- Hospedagens simples para Django: Railway, Render, DigitalOcean App Platform, ou uma VPS com Nginx + Gunicorn
- Guarde a pasta `documentos_privados/` em disco com backup (ou num armazenamento privado tipo S3)

## Próximos passos sugeridos

1. **WhatsApp automático**: lembrete 24h antes sem ninguém clicar, usando a API oficial
   do WhatsApp Business (Meta Cloud API) ou um provedor como Twilio/Zenvia. O ponto de
   ligação já existe: `servicos.mensagem_confirmacao`.
2. Retorno do portal: importar glosas e pagamentos para cada guia
3. Autorização prévia: guardar senha e validade, avisar quando a guia vencer
4. Pacotes de sessões (fisio/psico): controlar sessões autorizadas x realizadas
5. Relatórios: faltas por profissional, faturamento por convênio, produtividade
6. Lista de espera: avisar pacientes quando abrir um horário
