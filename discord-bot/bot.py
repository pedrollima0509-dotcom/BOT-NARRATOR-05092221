import os
import asyncio
import discord
from google import genai
from google.genai import types
from google.genai.errors import ClientError
from discord.ext import commands
from discord import app_commands
from datetime import datetime, timezone

import history as hist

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

# Free-tier models in priority order — lighter/cheaper models first to stay within free quota
PREFERRED_MODELS = [
    "gemini-2.0-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
    "gemini-2.5-flash",
    "gemini-flash-latest",
]


def get_best_model() -> str:
    try:
        available = [
            m.name
            for m in client.models.list()
            if "generateContent" in (m.supported_actions or [])
        ]
        print(f"📋 Modelos disponíveis: {available}")
        for preferred in PREFERRED_MODELS:
            for name in available:
                if preferred in name:
                    return name
        if available:
            return available[0]
    except Exception as e:
        print(f"⚠️  Erro ao listar modelos: {e}")
    return "gemini-1.5-flash"


def generate_with_fallback(prompt: str) -> str:
    """Try each model in PREFERRED_MODELS order; skip on quota (429) or not-found (404) errors."""
    errors = []
    for preferred in PREFERRED_MODELS:
        try:
            response = client.models.generate_content(
                model=preferred,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.85,
                    max_output_tokens=4096,
                ),
            )
            print(f"✅ Narração gerada com modelo: {preferred}")
            return response.text.strip()
        except ClientError as e:
            err_str = str(e)
            status = getattr(e, "status_code", None) or getattr(e, "code", None)
            print(f"⚠️  Modelo {preferred} falhou ({status}): {err_str[:200]}")
            if (
                status in (429, 404)
                or "RESOURCE_EXHAUSTED" in err_str
                or "NOT_FOUND" in err_str
                or "not found" in err_str.lower()
            ):
                errors.append(f"{preferred}: {'cota esgotada' if status == 429 else 'não disponível'}")
                continue
            raise
        except Exception as e:
            print(f"⚠️  Modelo {preferred} erro inesperado: {e}")
            errors.append(f"{preferred}: {e}")
            continue
    raise RuntimeError("Todos os modelos falharam: " + " | ".join(errors))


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
    await bot.tree.sync()
    print(f"✅ Bot conectado como {bot.user} (ID: {bot.user.id})")
    print(f"📡 Modelo Gemini selecionado: {model_name}")
    print(f"👁️  Monitorando {len(ACTION_CHANNELS)} canais de ação")
    print(f"🗂️  Slash commands sincronizados")


@bot.tree.command(name="historico", description="Exibe as últimas narrações do RP (filtre por jogador)")
@app_commands.describe(jogador="Nome do jogador para filtrar (opcional)", quantidade="Número de narrações (1-10, padrão 5)")
async def historico(
    interaction: discord.Interaction,
    jogador: str = None,
    quantidade: app_commands.Range[int, 1, 10] = 5,
):
    await interaction.response.defer(ephemeral=False)

    entries = hist.get_history(player_name=jogador, limit=quantidade)

    if not entries:
        msg = (
            f"Nenhuma narração encontrada para **{jogador}**." if jogador
            else "Nenhuma narração registrada ainda."
        )
        await interaction.followup.send(msg)
        return

    title = f"📜 Últimas {len(entries)} narração(ões)"
    if jogador:
        title += f" de **{jogador}**"

    chunks: list[str] = [f"## {title}\n"]

    for i, entry in enumerate(entries, 1):
        ts = entry.get("timestamp", "")
        try:
            dt = datetime.fromisoformat(ts)
            date_str = f"<t:{int(dt.timestamp())}:R>"
        except Exception:
            date_str = ts[:10]

        player = entry.get("player_name", "Desconhecido")
        channel = entry.get("channel_name", "?")
        action = entry.get("action", "")[:150]
        narration_preview = entry.get("narration", "")[:400]

        block = (
            f"**{i}. {player}** — #{channel} — {date_str}\n"
            f"> 📝 *{action}{'...' if len(entry.get('action','')) > 150 else ''}*\n"
            f"{narration_preview}{'...' if len(entry.get('narration','')) > 400 else ''}\n"
            f"{'─' * 40}\n"
        )
        chunks.append(block)

    full = "\n".join(chunks)

    if len(full) <= 2000:
        await interaction.followup.send(full)
    else:
        parts: list[str] = []
        current = ""
        for chunk in chunks:
            if len(current) + len(chunk) > 1900:
                parts.append(current)
                current = chunk
            else:
                current += chunk
        if current:
            parts.append(current)
        for part in parts:
            if part.strip():
                await interaction.followup.send(part)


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

            loop = asyncio.get_event_loop()
            narration_text = await loop.run_in_executor(
                None, generate_with_fallback, prompt
            )

            hist.save_narration(
                player_name=str(message.author.display_name),
                player_id=message.author.id,
                channel_name=message.channel.name,
                channel_id=message.channel.id,
                action=action,
                narration=narration_text,
            )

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
                out_chunks: list[str] = []
                current = ""
                for line in narration_text.split("\n"):
                    if len(current) + len(line) + 1 > 1900:
                        out_chunks.append(current)
                        current = line
                    else:
                        current = current + "\n" + line if current else line
                if current:
                    out_chunks.append(current)
                for out_chunk in out_chunks:
                    if out_chunk.strip():
                        await narration_channel.send(out_chunk)

            await message.add_reaction("📰")

        except Exception as e:
            print(f"❌ Erro ao gerar narração: {e}")
            await narration_channel.send(
                f"⚠️ Erro ao narrar a ação de {message.author.mention}. Tente novamente em instantes."
            )

    await bot.process_commands(message)


def run_bot():
    bot.run(DISCORD_TOKEN)
