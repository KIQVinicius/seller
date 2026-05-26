# 🚀 Production Setup - ImagenAI Full Stack

Guia completo para rodar o sistema em produção.

---

## 📋 Índice

1. [Requisitos](#requisitos)
2. [Configuração](#configuração)
3. [Startup](#startup)
4. [Fluxo de Operação](#fluxo-de-operação)
5. [Troubleshooting](#troubleshooting)
6. [API Endpoints](#api-endpoints)

---

## Requisitos

### Python
- Python 3.10+
- Dependências: `pip install -r requirements.txt`

### APIs (keys necessárias no .env)

| API | Chave | Obtenção |
|-----|-------|----------|
| **OpenAI** | `OPENAI_API_KEY` | https://platform.openai.com/api-keys |
| **Z-API** | `ZAPI_INSTANCE_ID` | https://z-api.io |
| **Z-API** | `ZAPI_INSTANCE_TOKEN` | https://z-api.io |
| **Z-API** | `ZAPI_CLIENT_TOKEN` | https://z-api.io |

### Portas Livres
- **8001** — Board API + Dashboard
- **8002** — Webhook Server (Z-API)

---

## Configuração

### 1️⃣ Clonar/Preparar Projeto

```bash
cd C:\Users\T-GAMER\Documents\IA\Bots\Atendimento
```

### 2️⃣ Preencher .env

Abra `.env` e preencha:

```bash
# OpenAI (Whisper + CrewAI)
OPENAI_API_KEY=sk-...seu-token-aqui...

# Z-API (WhatsApp)
ZAPI_INSTANCE_ID=seu_instance_id
ZAPI_INSTANCE_TOKEN=seu_token
ZAPI_CLIENT_TOKEN=seu_client_token

# Configurações (já preenchidas, customize se necessário)
WHATSAPP_NUMBER=5511975637189
BUSINESS_HOURS_START=8
BUSINESS_HOURS_END=20
```

**Onde obter as chaves:**

#### OpenAI API Key
1. Acesse https://platform.openai.com/api-keys
2. Crie uma nova chave
3. Copie e cole em `OPENAI_API_KEY`

#### Z-API Tokens
1. Acesse https://z-api.io
2. Crie uma instância do seu WhatsApp Business
3. Copie `INSTANCE_ID`, `INSTANCE_TOKEN`, `CLIENT_TOKEN`
4. Cole em `ZAPI_INSTANCE_ID`, `ZAPI_INSTANCE_TOKEN`, `ZAPI_CLIENT_TOKEN`

### 3️⃣ Instalar Dependências

```bash
pip install -r requirements.txt
```

---

## Startup

### Opção 1: Script Automático (RECOMENDADO)

```bash
python run_production.py
```

Isso roda:
- ✅ Board API (http://localhost:8001)
- ✅ Webhook Server (http://localhost:8002)
- ✅ Abre dashboard automaticamente
- ✅ Exibe instruções de configuração

### Opção 2: Manual (3 terminais)

**Terminal 1 — Board API:**
```bash
python run_board.py
```
Acesso: http://localhost:8001

**Terminal 2 — Webhook Server:**
```bash
python -m webhook.app
```
Endpoint: http://localhost:8002/webhook/messages

**Terminal 3 — Monitoramento (opcional):**
```bash
python -c "import time; print('Sistema rodando... Pressione Ctrl+C para parar'); import signal; signal.pause()"
```

---

## Fluxo de Operação

### Sequência Completa: Cliente → Agente → Resposta

```
┌─────────────────────────────────────────────────────────────┐
│ 1. CLIENTE envia mensagem WhatsApp                          │
└─────────────┬───────────────────────────────────────────────┘
              │
              ▼
┌─────────────────────────────────────────────────────────────┐
│ 2. Z-API recebe e faz POST para webhook                     │
│    http://localhost:8002/webhook/messages                   │
└─────────────┬───────────────────────────────────────────────┘
              │
              ▼
┌─────────────────────────────────────────────────────────────┐
│ 3. WEBHOOK processa:                                        │
│    • Se áudio → Transcrever com Whisper                     │
│    • Se texto → Usar direto                                 │
└─────────────┬───────────────────────────────────────────────┘
              │
              ▼
┌─────────────────────────────────────────────────────────────┐
│ 4. PIPELINE CrewAI:                                         │
│    • Busca histórico de conversa                            │
│    • TRIADOR analisa e decide qual agente                   │
│    • Agente processa (RECEPCIONISTA, BRIEFISTA, etc)        │
└─────────────┬───────────────────────────────────────────────┘
              │
              ▼
┌─────────────────────────────────────────────────────────────┐
│ 5. RESPOSTA gerada e enviada via Z-API                      │
│    (texto é postado direto no WhatsApp)                     │
└─────────────┬───────────────────────────────────────────────┘
              │
              ▼
┌─────────────────────────────────────────────────────────────┐
│ 6. HISTÓRICO salvo no banco de dados                        │
│    (cada mensagem + resposta é persistida)                  │
└─────────────┬───────────────────────────────────────────────┘
              │
              ▼
┌─────────────────────────────────────────────────────────────┐
│ 7. BOARD atualizado automaticamente                         │
│    • Novo card criado se necessário                         │
│    • Status atualizado conforme pipeline avança             │
│    • Dashboard mostra tudo em tempo real                    │
└─────────────────────────────────────────────────────────────┘
```

### Exemplo Real: Cliente Novo

```
[WhatsApp]
Cliente: "Oi! Quero fazer uma foto de produto"
         ↓
[Webhook recebe e transcreve]
         ↓
[TRIADOR analisa]
Resultado: next_agent=RECEPCIONISTA, state=INICIANDO
         ↓
[RECEPCIONISTA responde]
"Oi! Tudo bem? Bem-vindo à ImagenAI. 
Podemos criar fotos e vídeos profissionais com IA.
Conta mais sobre sua ideia!"
         ↓
[Histórico salvo]
         ↓
[Dashboard atualiza]
"Novo cliente adicionado: INICIANDO"
```

---

## 🔌 Integração Z-API

### Configurar Webhook em Z-API

1. Acesse https://z-api.io
2. Vá para sua instância
3. Configurações → Webhooks
4. Adicione novo webhook:
   - **URL**: `http://seu-dominio:8002/webhook/messages`
   - **Evento**: "Message Received"

### Expor Localmente (desenvolvimento)

Se está testando localmente, use **ngrok** ou **Cloudflare Tunnel**:

```bash
# ngrok
ngrok http 8002

# Resultado: https://abc123.ngrok.io
# Configure em Z-API: https://abc123.ngrok.io/webhook/messages
```

---

## 📊 Dashboard

Acesse: **http://localhost:8001**

### Lado Esquerdo: Monitor dos Bots
- 🤖 Agentes trabalhando
- 📊 Stats em tempo real
- 💬 Últimas mensagens
- 💰 Revenue (quando implementado)

### Lado Direito: Kanban Board
- 📋 **PRONTO** — cards aguardando você gerar imagem
- 🔄 **AJUSTE** — cliente pediu mudanças
- ✅ **ENTREGUE** — aprovado, pronto para enviar

---

## 🔴 Troubleshooting

### ❌ "Webhook não recebe mensagens"

**Causa**: Z-API não consegue acessar seu servidor

**Solução**:
1. Verifique se webhook está rodando: `http://localhost:8002/health`
2. Use ngrok/cloudflare para expor
3. Confirme URL em Z-API

### ❌ "Erro ao transcrever áudio"

**Causa**: OPENAI_API_KEY inválida ou Whisper API fora

**Solução**:
1. Teste sua chave: `curl -H "Authorization: Bearer $OPENAI_API_KEY" https://api.openai.com/v1/models`
2. Verifique saldo/créditos em https://platform.openai.com/account/usage/overview
3. Use áudio em formato MP3, WAV, M4A

### ❌ "Agentes não respondem"

**Causa**: CrewAI error, problema no pipeline

**Solução**:
1. Verifique logs em terminal
2. Confirme OPENAI_API_KEY
3. Teste com mensagem simples de texto

### ❌ "Board não atualiza"

**Causa**: Dashboard desatualizado (cache)

**Solução**:
1. Recarregue a página: F5
2. Limpe cache: Ctrl+Shift+R
3. Verifique se Board API está rodando (port 8001)

---

## 📡 API Endpoints

### Board API (http://localhost:8001)

| Método | Endpoint | Descrição |
|--------|----------|-----------|
| GET | `/` | Dashboard HTML |
| GET | `/board` | Kanban board simples |
| GET | `/api/board` | Cards JSON (todos) |
| GET | `/api/cards/{id}` | Card específico |
| GET | `/api/stats` | Estatísticas |
| POST | `/api/cards` | Criar novo card |
| POST | `/api/cards/{id}/upload` | Upload de imagem |
| POST | `/api/cards/{id}/ajuste` | Registrar ajuste |

### Webhook Server (http://localhost:8002)

| Método | Endpoint | Descrição |
|--------|----------|-----------|
| GET | `/health` | Health check |
| GET | `/` | Info do webhook |
| POST | `/webhook/messages` | Recebe mensagens Z-API |
| POST | `/webhook/status` | Status updates |

---

## 📝 Logs

Logs são salvos em: `./logs/imagenai.log`

Ver em tempo real:
```bash
tail -f logs/imagenai.log
```

---

## 🎯 Checklist Operacional

### Antes de Usar em Produção

- [ ] OPENAI_API_KEY validada
- [ ] Z-API tokens preenchidos e testados
- [ ] Webhook Z-API apontando para sua URL
- [ ] Ports 8001 e 8002 estão livres
- [ ] Dashboard abrindo corretamente
- [ ] Enviou mensagem de teste via WhatsApp
- [ ] Resposta chegou no WhatsApp
- [ ] Histórico salvo no banco
- [ ] Board atualizou com novo card
- [ ] Áudio transcrevido corretamente

### Monitoramento Diário

- [ ] Verificar logs de erro
- [ ] Validar respostas dos agentes
- [ ] Verificar performance (resposta < 30s)
- [ ] Backup do banco de dados

---

## 🆘 Suporte

Se algo quebrar:

1. Verifique os logs: `logs/imagenai.log`
2. Teste endpoints com curl/Postman
3. Confirme todas as keys em `.env`
4. Reinicie os servidores: `Ctrl+C` → `python run_production.py`

---

**🎉 Sistema pronto para operação!** 🚀
