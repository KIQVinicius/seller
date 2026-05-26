# 🚀 ImagenAI Board - Demo Completa

## O que vai acontecer

Você vai ver **ao vivo** o sistema funcionando:

1. ✅ **Backend FastAPI** iniciando em `http://localhost:8001`
2. 🌐 **Dashboard** abrindo automaticamente no navegador
3. 📋 **Teste simulado** criando cards, gerando imagens, pedindo ajustes
4. 📊 **Board Kanban** atualizando em tempo real com os dados

---

## Como executar

### Opção 1: Automático (RECOMENDADO) 🎯

```bash
python start_demo.py
```

Isso faz tudo de uma vez:
- Inicia o servidor
- Abre o dashboard no navegador
- Roda o teste simulado
- Exibe o fluxo em tempo real no terminal

### Opção 2: Manual

**Terminal 1 — Inicia o servidor:**
```bash
python run_board.py
```

Aguarde aparecer:
```
🎨 ImagenAI Board - Rodando em http://localhost:8001
```

**Terminal 2 — Abre o dashboard:**
```
Abra no navegador: http://localhost:8001
```

**Terminal 3 — Roda o teste mocado:**
```bash
python test_mock_flow.py
```

---

## O que ver no teste

### Fase 1: Agentes Criam Cards
```
📋 [João Silva] Agent criando card para Foto de Produto...
✅ Card #1 criado! Status: PRONTO
```

Cards aparecem na coluna **PRONTO PARA GERAR** do dashboard.

### Fase 2: Você Gera Imagens
```
📸 [João Silva] Você subindo imagem gerada...
✅ Imagem salva! Card movido para ENTREGUE
```

Card muda para a coluna **PRONTO PARA ENVIAR** com a imagem exibida.

### Fase 3: Cliente Pede Ajuste
```
🔄 [João Silva] Cliente pedindo ajuste: 'Aumenta um pouco mais o brilho...'
✅ Ajuste registrado! Card movido para AJUSTE
```

Card aparece em **EM AJUSTE** com o feedback do cliente visível.

### Resultado Final
```
📊 RESUMO FINAL
Total de cards processados: 3
  • Pronto para gerar: 1
  • Em ajuste: 0
  • Entregues: 2
```

---

## No Dashboard

A cada ação do teste, você vê:

| Coluna | O que significa |
|--------|-----------------|
| 📋 **Pronto para Gerar** | Cards aguardando geração no Magnific |
| 🔄 **Em Ajuste** | Cliente pediu mudanças, novo prompt gerado |
| ✅ **Pronto para Enviar** | Imagem aprovada, pronta para o cliente |

**Funcionalidades do Dashboard:**

- 📋 **Copiar Prompt** — Copia o prompt para gerar no Magnific
- 🖼️ **Ver Referência** — Abre a imagem de referência do cliente
- 📸 **Imagem Gerada** — Você faz upload da URL da imagem gerada
- 🔄 **Pedir Ajuste** — Cliente pede mudanças (feedback + novo prompt)

---

## Requisitos

```bash
pip install fastapi uvicorn httpx pydantic
```

Se não tiver, execute:
```bash
pip install -r requirements.txt
```

---

## Estrutura de Dados Mocados

**3 clientes simulados:**

1. **João Silva** — Foto de Produto (eletrônico)
2. **Maria Santos** — Avatar Virtual (anime)
3. **Carlos Oliveira** — Vídeo Curto (Instagram Reels)

Cada um passa por:
- Criação do card (PRONTO)
- Upload de imagem (ENTREGUE)
- Ajuste opcional (AJUSTE → ENTREGUE)

---

## Próximos Passos (não automatizados)

Após o teste, o server continua rodando. Você pode:

✅ Criar cards manualmente via API  
✅ Fazer upload de suas próprias imagens  
✅ Testar a funcionalidade de ajustes  
✅ Integrar com WhatsApp via Z-API (próxima etapa)  

---

## Parar o Demo

```
Pressione Ctrl+C no terminal onde rodou start_demo.py
```

---

## Dúvidas?

- **Dashboard não abre?** Acesse manualmente: `http://localhost:8001`
- **Server não inicia?** Verifique se porta 8001 está livre
- **Teste congela?** Aguarde alguns segundos (primeira execução é mais lenta)

---

🎨 **Bora ver a magia acontecer!** 🚀
