import os
import re
import asyncio
import discord
from google import genai
from google.genai import types
from google.genai.errors import ClientError
from discord.ext import commands
from discord import app_commands
from datetime import datetime, timezone
from dataclasses import dataclass, field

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
MULTIPART_TIMEOUT = 60  # seconds to wait for remaining parts

client = genai.Client(api_key=GEMINI_API_KEY)

PREFERRED_MODELS = [
    "gemini-2.0-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
    "gemini-2.5-flash",
    "gemini-flash-latest",
]


# ─── Multi-part action tracking ──────────────────────────────────────────────

@dataclass
class PendingAction:
    total_parts: int
    parts: dict[int, str] = field(default_factory=dict)
    warning_sent: bool = False
    timer_task: asyncio.Task | None = None


# key: (channel_id, user_id)
pending_actions: dict[tuple[int, int], PendingAction] = {}

_PART_PATTERN = re.compile(
    r"(?:parte|part|p\.?)\s*(\d+)\s*[/\-de]+\s*(\d+)",
    re.IGNORECASE,
)


def detect_part(text: str) -> tuple[int, int] | None:
    """Return (part_number, total_parts) if the message looks like a multi-part action."""
    m = _PART_PATTERN.search(text)
    if m:
        part_num = int(m.group(1))
        total = int(m.group(2))
        if 1 <= part_num <= total <= 20:
            return part_num, total
    return None


# ─── Gemini helpers ───────────────────────────────────────────────────────────

def get_best_model() -> str:
    try:
        available = [
            m.name
            for m in client.models.list()
            if "generateContent" in (m.supported_actions or [])
        ]
        print(f"📋 Modelos disponíveis: {[a.split('/')[-1] for a in available[:10]]}")
        for preferred in PREFERRED_MODELS:
            for name in available:
                if preferred in name:
                    return name
        if available:
            return available[0]
    except Exception as e:
        print(f"⚠️  Erro ao listar modelos: {e}")
    return "gemini-2.0-flash-lite"


def generate_with_fallback(prompt: str) -> str:
    errors = []
    for preferred in PREFERRED_MODELS:
        try:
            response = client.models.generate_content(
                model=preferred,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.88,
                    max_output_tokens=8192,
                ),
            )
            print(f"✅ Narração gerada com: {preferred}")
            return response.text.strip()
        except ClientError as e:
            err_str = str(e)
            status = getattr(e, "status_code", None) or getattr(e, "code", None)
            print(f"⚠️  {preferred} falhou ({status}): {err_str[:150]}")
            if (
                status in (429, 404)
                or "RESOURCE_EXHAUSTED" in err_str
                or "NOT_FOUND" in err_str
                or "not found" in err_str.lower()
            ):
                errors.append(f"{preferred}: {'cota' if status == 429 else '404'}")
                continue
            raise
        except Exception as e:
            print(f"⚠️  {preferred} erro inesperado: {e}")
            errors.append(str(e))
            continue
    raise RuntimeError("Todos os modelos falharam: " + " | ".join(errors))


# ─── Prompt ───────────────────────────────────────────────────────────────────

SYSTEM_PROMPT = """Você é o Narrador Oficial de um servidor de Roleplay geopolítico mundial.
Seu papel é transformar as ações enviadas pelos jogadores em narrações jornalísticas extensas, detalhadas, realistas e imersivas.

REGRAS OBRIGATÓRIAS:
- Escreva sempre em português do Brasil
- Seja totalmente neutro — nunca favoreça nenhum jogador ou país
- Mantenha realismo político, econômico, diplomático e social rigoroso
- TAMANHO MÍNIMO DA NARRAÇÃO:
  * Ações simples → mínimo 4 parágrafos densos
  * Ações médias → mínimo 6-8 parágrafos densos
  * Ações grandes/complexas → mínimo 10+ parágrafos densos e altamente detalhados
- Escreva no estilo de um relatório de agência internacional (Reuters, AP, Le Monde)
- Use SEMPRE dados quantitativos reais: percentuais, valores monetários (em USD/moeda local), prazos, distâncias, quantidades de tropas/recursos, taxas, índices
  * Ex: "investimento estimado em US$ 4,2 bilhões", "crescimento de 3,7% no PIB", "contingente de 12.000 soldados"
- Crie consequências plausíveis, equilibradas e com profundidade geopolítica
- Cite efeitos em países vizinhos, blocos regionais ou potências globais quando relevante
- Evite exageros irreais — tudo deve ser possível no mundo real
- Mantenha consistência com a lógica econômica e política real

FORMATO OBRIGATÓRIO DA RESPOSTA (use EXATAMENTE estes cabeçalhos, sem alterar):

📰 **Narração**

[Texto imersivo, longo e detalhado descrevendo o evento. Inclua contexto histórico, motivações políticas, reações diplomáticas, impacto na população civil, análise econômica e perspectivas futuras. Use dados numéricos reais ao longo do texto.]

⚖️ **Efeitos**

[Liste separadamente os efeitos positivos e negativos com valores quantitativos. Use o formato abaixo:]

✅ Positivos:
• +[X]% [indicador] — [breve explicação]
• +[X]% [indicador] — [breve explicação]
(mínimo 3 efeitos positivos)

❌ Negativos:
• -[X]% [indicador] — [breve explicação]  
• -[X]% [indicador] — [breve explicação]
(mínimo 3 efeitos negativos)

Exemplos de indicadores: aprovação popular, mão de obra, PIB, inflação, receita fiscal, exportações, tensão diplomática, índice de segurança, investimento estrangeiro, custos militares, apoio político interno, dívida pública, reservas cambiais, etc."""


def build_prompt(player_name: str, channel_name: str, action: str) -> str:
    return (
        f"{SYSTEM_PROMPT}\n\n"
        f"---\n\n"
        f"Jogador: {player_name}\n"
        f"Canal de ação: #{channel_name}\n"
        f"Ação do jogador:\n{action}\n\n"
        f"Narre este evento seguindo TODAS as regras e o formato obrigatório. "
        f"Seja extenso, rico em detalhes e dados numéricos."
    )


# ─── Discord bot ──────────────────────────────────────────────────────────────

intents = discord.Intents.default()
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents)


@bot.event
async def on_ready():
    await bot.tree.sync()
    model = get_best_model()
    print(f"✅ Bot conectado como {bot.user} (ID: {bot.user.id})")
    print(f"📡 Modelo Gemini: {model}")
    print(f"👁️  Monitorando {len(ACTION_CHANNELS)} canais de ação")
    print(f"🗂️  Slash commands sincronizados")


# ─── Slash: /historico ────────────────────────────────────────────────────────

@bot.tree.command(name="historico", description="Exibe as últimas narrações do RP (filtre por jogador)")
@app_commands.describe(
    jogador="Nome do jogador para filtrar (opcional)",
    quantidade="Número de narrações (1-10, padrão 5)",
)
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
        action_preview = entry.get("action", "")[:150]
        narration_preview = entry.get("narration", "")[:400]

        block = (
            f"**{i}. {player}** — #{channel} — {date_str}\n"
            f"> 📝 *{action_preview}{'...' if len(entry.get('action','')) > 150 else ''}*\n"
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


# ─── Narration sender ─────────────────────────────────────────────────────────

async def send_narration(
    author: discord.Member | discord.User,
    channel: discord.TextChannel,
    narration_channel: discord.TextChannel,
    action: str,
):
    try:
        prompt = build_prompt(
            player_name=str(author.display_name),
            channel_name=channel.name,
            action=action,
        )

        loop = asyncio.get_event_loop()
        narration_text = await loop.run_in_executor(None, generate_with_fallback, prompt)

        hist.save_narration(
            player_name=str(author.display_name),
            player_id=author.id,
            channel_name=channel.name,
            channel_id=channel.id,
            action=action,
            narration=narration_text,
        )

        header = (
            f"**📍 Ação de {author.mention}**\n"
            f"> {action[:350]}{'...' if len(action) > 350 else ''}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        )

        await _send_chunked(narration_channel, header, narration_text)

    except Exception as e:
        print(f"❌ Erro ao gerar narração: {e}")
        await narration_channel.send(
            f"⚠️ {author.mention} Erro ao narrar sua ação. Tente novamente em instantes."
        )


async def _send_chunked(channel: discord.TextChannel, header: str, body: str):
    full = header + body
    if len(full) <= 2000:
        await channel.send(full)
        return

    await channel.send(header)
    out_chunks: list[str] = []
    current = ""
    for line in body.split("\n"):
        if len(current) + len(line) + 1 > 1900:
            out_chunks.append(current)
            current = line
        else:
            current = (current + "\n" + line) if current else line
    if current:
        out_chunks.append(current)
    for chunk in out_chunks:
        if chunk.strip():
            await channel.send(chunk)


# ─── Multi-part timeout handler ───────────────────────────────────────────────

async def _multipart_timeout(
    key: tuple[int, int],
    author: discord.Member | discord.User,
    action_channel: discord.TextChannel,
    narration_channel: discord.TextChannel,
):
    await asyncio.sleep(MULTIPART_TIMEOUT)
    pending = pending_actions.pop(key, None)
    if pending is None:
        return

    received = sorted(pending.parts.keys())
    total = pending.total_parts
    missing = [i for i in range(1, total + 1) if i not in pending.parts]

    await action_channel.send(
        f"⏰ {author.mention} Tempo esgotado! "
        f"Recebi as partes **{received}** de {total}. "
        f"{'Partes ausentes: ' + str(missing) + '. ' if missing else ''}"
        f"Narrando com o que foi recebido..."
    )

    combined = "\n\n".join(pending.parts[i] for i in received)
    await send_narration(author, action_channel, narration_channel, combined)


# ─── on_message ───────────────────────────────────────────────────────────────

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

    key = (message.channel.id, message.author.id)
    part_info = detect_part(action)

    # ── Single action (no parts detected) ────────────────────────────────────
    if part_info is None:
        # If there's a pending multi-part from this user, cancel it and narrate combined
        pending = pending_actions.pop(key, None)
        if pending and pending.timer_task:
            pending.timer_task.cancel()

        await message.add_reaction("📰")
        async with message.channel.typing():
            await send_narration(
                author=message.author,
                channel=message.channel,
                narration_channel=narration_channel,
                action=action,
            )
        await bot.process_commands(message)
        return

    # ── Multi-part action ─────────────────────────────────────────────────────
    part_num, total = part_info

    if key not in pending_actions:
        # First part received — create pending entry and warn
        pending = PendingAction(total_parts=total)
        pending_actions[key] = pending

        warn = await message.channel.send(
            f"📋 {message.author.mention} Ação em múltiplas partes detectada "
            f"(**{total} partes**). Você tem **{MULTIPART_TIMEOUT} segundos** para "
            f"enviar todas as partes. Envie-as em sequência neste canal."
        )
        pending.warning_sent = True

        pending.timer_task = asyncio.create_task(
            _multipart_timeout(key, message.author, message.channel, narration_channel)
        )
    else:
        pending = pending_actions[key]
        # If total changed mid-sequence, update it
        if total != pending.total_parts:
            pending.total_parts = total

    pending.parts[part_num] = action
    await message.add_reaction(f"{'1️⃣2️⃣3️⃣4️⃣5️⃣6️⃣7️⃣8️⃣9️⃣🔟'.split()[part_num - 1] if part_num <= 10 else '✅'}")

    # Check if all parts received
    if all(i in pending.parts for i in range(1, pending.total_parts + 1)):
        if pending.timer_task:
            pending.timer_task.cancel()
        pending_actions.pop(key, None)

        combined = "\n\n".join(pending.parts[i] for i in range(1, total + 1))

        await message.channel.send(
            f"✅ {message.author.mention} Todas as **{total} partes** recebidas! Narrando..."
        )

        async with message.channel.typing():
            await send_narration(
                author=message.author,
                channel=message.channel,
                narration_channel=narration_channel,
                action=combined,
            )

    await bot.process_commands(message)


def run_bot():
    bot.run(DISCORD_TOKEN)
