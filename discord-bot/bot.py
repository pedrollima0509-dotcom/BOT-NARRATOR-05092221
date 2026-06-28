import os
import discord
from google import genai
from google.genai import types
from discord.ext import commands

DISCORD_TOKEN = os.environ["DISCORD_BOT_TOKEN"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]

ACTION_CHANNELS = {
    1504513267840717012,
    1504513079961059348,
    1504513335981379674,
    1519081613642829885,
}

NARRATION_CHANNEL_ID = 1504215496201867325

client = genai.Client(api_key=GEMINI_API_KEY)

PREFERRED_MODELS = [
    "gemini-2.0-flash",
    "gemini-1.5-pro",
    "gemini-1.5-flash",
    "gemini-pro",
]

def get_best_model() -> str:
    try:
        available = [
            m.name
            for m in client.models.list()
            if "generateContent" in (m.supported_actions or [])
        ]
        for preferred in PREFERRED_MODELS:
            for name in available:
                if preferred in name:
                    return name
        if available:
            return available[0]
    except Exception as e:
        print(f"⚠️  Erro ao listar modelos: {e}")
    return "gemini-2.0-flash"


SYSTEM_PROMPT = """Você é o Narrador Oficial de um servidor de Roleplay geopolítico mundial.
Seu papel é transformar as ações enviadas pelos jogadores em narrações jornalísticas detalhadas, realistas e imersivas.

REGRAS OBRIGATÓRIAS:
- Escreva sempre em português do Brasil
- Seja totalmente neutro — nunca favoreça nenhum jogador ou país
- Mantenha realismo político, econômico, diplomático e social
- Adapte o tamanho da narração à complexidade da ação:
  * Ações simples → narração curta e objetiva (2-3 parágrafos)
  * Ações médias → narração detalhada (4-6 parágrafos)
  * Ações grandes/complexas → narração longa e aprofundada (7+ parágrafos)
- Escreva no estilo de um relatório internacional ou cobertura jornalística de eventos globais
- Crie consequências plausíveis e equilibradas baseadas na ação
- Evite exageros irreais ou resultados "perfeitos"
- Mantenha consistência com a lógica de mundo real

FORMATO OBRIGATÓRIO DA RESPOSTA (use exatamente estes cabeçalhos):

📰 **Narração**

[Texto imersivo, detalhado e realista descrevendo o evento como se estivesse acontecendo no mundo do RP]

✅ **Pontos positivos**

[Impactos positivos, benefícios econômicos, políticos ou sociais da ação]

❌ **Pontos negativos**

[Riscos, consequências negativas, instabilidade ou problemas gerados pela ação]"""


def build_prompt(player_name: str, channel_name: str, action: str) -> str:
    return (
        f"{SYSTEM_PROMPT}\n\n"
        f"---\n\n"
        f"Jogador: {player_name}\n"
        f"Canal de ação: #{channel_name}\n"
        f"Ação do jogador: {action}\n\n"
        f"Narre este evento seguindo todas as regras e o formato obrigatório."
    )


intents = discord.Intents.default()
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents)
model_name: str = "gemini-2.0-flash"


@bot.event
async def on_ready():
    global model_name
    model_name = get_best_model()
    print(f"✅ Bot conectado como {bot.user} (ID: {bot.user.id})")
    print(f"📡 Modelo Gemini selecionado: {model_name}")
    print(f"👁️  Monitorando {len(ACTION_CHANNELS)} canais de ação")


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return

    if message.channel.id not in ACTION_CHANNELS:
        await bot.process_commands(message)
        return

    action = message.content.strip()
    if not action:
        return

    narration_channel = bot.get_channel(NARRATION_CHANNEL_ID)
    if narration_channel is None:
        print(f"⚠️  Canal de narração {NARRATION_CHANNEL_ID} não encontrado.")
        return

    async with message.channel.typing():
        try:
            prompt = build_prompt(
                player_name=str(message.author.display_name),
                channel_name=message.channel.name,
                action=action,
            )

            response = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.85,
                    max_output_tokens=4096,
                ),
            )

            narration_text = response.text.strip()

            header = (
                f"**📍 Ação registrada por {message.author.mention}**\n"
                f"> {action[:300]}{'...' if len(action) > 300 else ''}\n"
                f"─────────────────────────────────\n"
            )

            full_message = header + narration_text

            if len(full_message) <= 2000:
                await narration_channel.send(full_message)
            else:
                await narration_channel.send(header)
                chunks: list[str] = []
                current = ""
                for line in narration_text.split("\n"):
                    if len(current) + len(line) + 1 > 1900:
                        chunks.append(current)
                        current = line
                    else:
                        current = current + "\n" + line if current else line
                if current:
                    chunks.append(current)
                for chunk in chunks:
                    if chunk.strip():
                        await narration_channel.send(chunk)

            await message.add_reaction("📰")

        except Exception as e:
            print(f"❌ Erro ao gerar narração: {e}")
            await narration_channel.send(
                f"⚠️ Erro ao narrar a ação de {message.author.mention}. Tente novamente em instantes."
            )

    await bot.process_commands(message)


def run_bot():
    bot.run(DISCORD_TOKEN)
