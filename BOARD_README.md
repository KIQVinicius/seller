# 🎨 ImagenAI Board - Guia de Uso

## O que é?

Um quadro Kanban **local** que coordena o fluxo de geração de imagens entre os agentes e você.

**Fluxo:**
```
Agentes deixam PRONTO (imagem ref + prompt)
           ↓
    Você gera no Magnific
           ↓
  Você sobe resultado no BOARD
           ↓
Agentes fazem negociação e fechamento
```

---

## 🚀 Como rodar?

**Em um terminal separado:**

```bash
cd C:\Users\T-GAMER\Documents\IA\Bots\Atendimento
python run_board.py
```

Acesse: **http://localhost:8001**

---

## 📋 Colunas do Board

### 1️⃣ **PRONTO PARA GERAR** (amarelo)
- ✅ Imagem de referência disponível
- ✅ Prompt otimizado pronto
- ✅ Você copia o prompt e gera no Magnific (web)

**Ações:**
- 📋 **Copiar Prompt** — copia pra clipboard
- 🖼️ **Ver Referência** — abre a imagem de ref
- 📸 **Imagem Gerada** — sobe a URL da imagem gerada

### 2️⃣ **EM AJUSTE** (vermelho)
- 🔄 Cliente pediu ajuste no Telegram/WhatsApp
- ✏️ Prompt foi regenerado automaticamente
- Você gera NOVAMENTE com o novo prompt

**Ações:**
- 📋 **Copiar Prompt** — copia o prompt ATUALIZADO
- 📸 **Imagem Gerada** — sobe a nova versão

### 3️⃣ **PRONTO PARA ENVIAR** (verde)
- ✅ Imagem final aprovada
- ✅ Pronta pra cliente baixar/imprimir
- 🔄 Se cliente pedir ajuste, volta pra coluna 2

---

## 🔄 Fluxo passo-a-passo

### **Quando você recebe um card pronto:**

1. **Abra o board** → http://localhost:8001
2. **Vá pra "PRONTO PARA GERAR"**
3. **Clique em "Copiar Prompt"**
4. **Abra Magnific web** (seu Premium+)
5. **Cole o prompt** → gera a imagem (1K ou 2K = unlimited)
6. **Copie a URL** da imagem gerada
7. **Volte pro board**
8. **Clique "Imagem Gerada"**
9. **Cole a URL** → confirma

✅ **Imagem move pra "PRONTO PARA ENVIAR"**

### **Se cliente pedir ajuste:**

1. **Você vê uma mensagem** no Telegram/WhatsApp (notificação)
2. **Card aparece em "EM AJUSTE"**
3. **Prompt foi regenerado** automaticamente pelos agentes
4. **Repita o processo acima** com o novo prompt

---

## 🔗 Integração com WhatsApp

**Fluxo automático:**

```
Cliente envia briefing
        ↓
Bot coleta info (BRIEFING)
        ↓
Bot gera prompt (PRODUCAO)
        ✨ Card aparece no BOARD
        ↓
[VOCÊ: gera imagem no Magnific]
        ↓
[VOCÊ: sobe URL no board]
        ↓
Bot vê imagem → NEGOCIADOR faz pitch
        ↓
Cliente aprova ou pede ajuste
        ↓
Se ajuste: regenera prompt → volta pra coluna AJUSTE
Se aprova: move pra ENTREGUE → fecha pedido
```

---

## 📊 Estatísticas

No topo do board você vê:
- **Pronto**: quantos cards aguardando geração
- **Ajuste**: quantos pedindo regeneração
- **Entregue**: quantos já foram pra cliente

---

## 🎯 Benefícios

✅ **Zero custo** — usa seu Magnific unlimited (1K/2K)  
✅ **Flexível** — você aprova antes de enviar  
✅ **Automático** — agentes cuidam da negociação  
✅ **Simples** — interface clara e intuitiva  
✅ **Local** — funciona offline/isolado  

---

## ⚙️ API Endpoints (se quiser integrar)

```bash
# Listar board completo
GET http://localhost:8001/api/board

# Criar novo card (agentes chamam)
POST http://localhost:8001/api/cards
{
  "phone": "5511999999999",
  "cliente_nome": "Cliente X",
  "imagem_referencia_url": "https://...",
  "prompt": "professional food photography..."
}

# Upload de imagem gerada
POST http://localhost:8001/api/cards/{id}/upload
{
  "imagem_final_url": "https://..."
}

# Registrar ajuste
POST http://localhost:8001/api/cards/{id}/ajuste
{
  "feedback": "Aumenta contraste",
  "novo_prompt": "professional food... high contrast..."
}
```

---

## 💡 Dicas

- **Abra o board em outra aba** pra acompanhar em tempo real
- **Use 1K/2K** nas gerações (unlimited no seu Premium+)
- **4K consome créditos** — evite enquanto testa
- **Imagens de qualidade** chegam em ~30-60s (Nano Banana 2)

---

Pronto! Seu fluxo de geração está automatizado com custo ZERO! 🚀
