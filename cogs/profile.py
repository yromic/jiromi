# cogs/profile.py

import discord
from discord import app_commands
from discord.ext import commands
from utils.math_utils import xp_for_next_level
from services.image_service import render_profile_bento, render_rank_card
from utils.badge_data import BADGE_ICONS, BADGE_META, TITLE_META
from utils.i18n import format_duration, get_context_language, t
from utils.interaction_responses import send_interaction_error
from utils.views import ExecutorView

class Profile(commands.Cog):
    def __init__(self, bot, db):
        self.bot = bot
        self.db = db

    # Mapping ID Database -> Emoji Visual
    BADGE_ICONS = {
    # Badge lama
    "badge_echo_mark": "<:speaker_jiromi:1467342396986757212>",
    "badge_sound_sigil": "<:shield_jiromi:1467342758921506838>",
    "badge_unbroken_seal": "<:fire_jiromi:1467342251674964090>",
    "badge_voice_order": "<:sword_jiromi:1467342441542586410>",
    "badge_resonant_path": "<:star_jiromi:1467342479710883924>",

    # Badge baru
    "badge_quiet_anchor": "<:anchor_jiromi:1467342312358281404>",
    "badge_steady_flame": "<:candle_jiromi:1467342528520126536>",
    "badge_common_path": "<:track_jiromi:1467342573374017667>",
    "badge_still_here": "<:tree_jiromi:1467342354632413392>",
    }

    @app_commands.command(name="rank", description="Lihat peringkat server dan member di sekitarnya.")
    @app_commands.describe(member="Pilih member untuk melihat peringkatnya di server.")
    async def rank(self, interaction: discord.Interaction, member: discord.Member = None):
        # [FIX 1] Lakukan Defer DI AWAL.
        # Ini memberitahu Discord: "Sabar ya, lagi loading".
        # Bot punya waktu 15 menit, bukan cuma 3 detik.
        await interaction.response.defer()
        if interaction.guild is None:
            return await interaction.followup.send(t("en", "common.guild_only"), ephemeral=True)

        lang = await get_context_language(self.db, interaction.guild.id)
        member = member or interaction.user
        
        # 1. Ambil Context Ranking
        # Proses ini berat karena membaca seluruh database user di guild.
        # Untungnya kita sudah defer, jadi aman.
        rank_pos, total_members, above, below = await self._get_rank_context(interaction.guild.id, member.id)
        
        if not rank_pos:
            # [FIX 2] Gunakan followup.send karena sudah di-defer
            return await interaction.followup.send(
                t(lang, "profile.rank_no_data"),
                ephemeral=True,
            )

        # 2. Ambil Data User (XP/Level)
        user_data = await self.db.get_user_data(member.id, interaction.guild.id)
        
        # 3. Ambil Title (Safe Render Logic yang baru)
        active_title, _, _ = await self.db.get_user_gamification_profile(member.id, interaction.guild.id)
        
        # Logic Title (Menggunakan META yang baru kita fix tadi)
        # Import TITLE_META perlu ada di file ini (dari utils.badge_data)
        title_str = ""
        if active_title:
            if active_title in TITLE_META:
                title_name = TITLE_META[active_title]['name']
            else:
                title_name = active_title.replace("title_", "").replace("_", " ").title()
            title_str = f" — {title_name}"

        # 4. Coba render Rank Card (Hybrid + Auto-Fallback)
        lvl = user_data['level']
        xp = user_data['xp']
        floor = xp_for_next_level(lvl - 1) if lvl > 0 else 0
        ceiling = xp_for_next_level(lvl)
        current_in_lvl = max(0, xp - floor)
        needed_in_lvl = max(1, ceiling - floor)
        ratio = current_in_lvl / needed_in_lvl
        v_mins_total = user_data['total_voice_mins']
        v_hours, v_rem_mins = divmod(v_mins_total, 60)
        chat_count = user_data.get('total_chat_events', 0)

        img_buf = await render_rank_card(
            avatar_url=member.display_avatar.url,
            display_name=member.display_name,
            username=member.name,
            rank=rank_pos,
            level=lvl,
            current_xp=current_in_lvl,
            next_xp=needed_in_lvl,
            ratio=ratio,
            chat_count=chat_count,
            voice_hours=v_hours,
            voice_mins=v_rem_mins,
            lang=lang,
        )
        if img_buf is not None:
            await interaction.followup.send(file=discord.File(img_buf, filename="rank_card.png"))
            return

        # Fallback: Render Embed (Warna Slate/Abu kebiruan)
        embed = discord.Embed(color=discord.Color.from_rgb(96, 125, 139)) 
        
        embed.set_author(name=t(lang, "profile.rank_author", guild_name=interaction.guild.name), icon_url=member.display_avatar.url)
        embed.title = f"{member.display_name}{title_str}"

        # BLOK 1: Posisi
        embed.add_field(
            name=t(lang, "profile.rank_field_position"),
            value=t(lang, "profile.rank_field_position_val", rank=rank_pos, total=total_members),
            inline=True,
        )

        # BLOK 2: Status Singkat
        voice_str = format_duration(user_data['total_voice_mins'], lang)

        embed.add_field(
            name=t(lang, "profile.rank_field_activity"),
            value=t(lang, "profile.rank_field_activity_val", level=user_data['level'], voice=voice_str),
            inline=True,
        )

        # BLOK 3: Konteks Sosial (Tetangga)
        # Tetangga Atas
        if above:
            above_lines = [f"#{rank_pos - (i+1)} <@{r['user_id']}>" for i, r in enumerate(reversed(above))]
            above_str = "\n".join(above_lines)
        else:
            above_str = t(lang, "profile.rank_top_of_server")

        # Tetangga Bawah
        if below:
            below_lines = [f"#{rank_pos + (i+1)} <@{r['user_id']}>" for i, r in enumerate(below)]
            below_str = "\n".join(below_lines)
        else:
            below_str = t(lang, "profile.rank_bottom_of_server")
        
        embed.add_field(name=t(lang, "profile.rank_field_above"), value=above_str, inline=True)
        embed.add_field(name=t(lang, "profile.rank_field_below"), value=below_str, inline=True)

        embed.set_footer(text=t(lang, "profile.rank_footer"))
        
        # [FIX 3] Kirim menggunakan followup, bukan response.send_message
        await interaction.followup.send(embed=embed)

    # --- TITLE SYSTEM COMMANDS ---
    
    title_group = app_commands.Group(name="title", description="Kelola julukan profilmu.")

    @app_commands.command(name="profile", description="Lihat perjalanan, aktivitas, dan pencapaian member.")
    @app_commands.describe(member="Pilih member untuk melihat perjalanan dan pencapaiannya.")
    async def profile(self, interaction: discord.Interaction, member: discord.Member = None):
        await interaction.response.defer()
        if interaction.guild is None:
            return await interaction.followup.send(t("en", "common.guild_only"), ephemeral=True)

        lang = await get_context_language(self.db, interaction.guild.id)
        member = member or interaction.user

        # 1. AMBIL DATA DULU (Database Call Harus Paling Atas)
        # Kita butuh data active_title sebelum memprosesnya
        user_data = await self.db.get_user_data(member.id, interaction.guild.id)
        active_title, badges, _ = await self.db.get_user_gamification_profile(member.id, interaction.guild.id)

        # 2. PROSES LOGIKA TITLE (Safe Render)
        title_text = t(lang, "profile.default_title")

        if active_title:
            # Coba ambil dari META pusat
            if active_title in TITLE_META:
                title_text = TITLE_META[active_title]['name']
            else:
                # Fallback: Format ID jadi Tulisan Rapi
                title_text = active_title.replace("title_", "").replace("_", " ").title()

        # 3. Hitung Durasi Perjalanan (Journey Age)
        if member.joined_at:
            delta = discord.utils.utcnow() - member.joined_at
            days_joined = delta.days
            journey_str = t(lang, "profile.journey_days", days=days_joined)
        else:
            journey_str = t(lang, "profile.journey_recent")

        lvl = user_data['level']
        xp = user_data['xp']
        floor = xp_for_next_level(lvl - 1) if lvl > 0 else 0
        ceiling = xp_for_next_level(lvl)
        current = xp - floor
        needed = ceiling - floor
        remaining = max(0, ceiling - xp)
        ratio = current / needed if needed > 0 else 1
        filled = max(0, min(10, int(ratio * 10)))
        bar = "▓" * filled + "░" * (10 - filled)
        fmt = (lambda value: f"{value:,}".replace(",", ".")) if lang == "id" else (lambda value: f"{value:,}")

        # 4. MULAI BIKIN EMBED
        embed = discord.Embed(color=discord.Color.from_rgb(129, 199, 132))
        
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.title = t(lang, "profile.title", name=member.display_name)

        embed.add_field(
            name=t(lang, "profile.field_member"),
            value=f"{member.mention}\n{journey_str}",
            inline=False,
        )

        # BLOK 2: Kehadiran
        v_mins = user_data['total_voice_mins']
        if v_mins < 60: voice_desc = t(lang, "profile.voice_desc_low")
        elif v_mins < 600: voice_desc = t(lang, "profile.voice_desc_mid")
        else: voice_desc = t(lang, "profile.voice_desc_high")
        
        chat_count = user_data.get('total_chat_events', 0)
        if chat_count < 50: chat_desc = t(lang, "profile.chat_desc_low")
        elif chat_count < 500: chat_desc = t(lang, "profile.chat_desc_mid")
        else: chat_desc = t(lang, "profile.chat_desc_high")

        embed.add_field(
            name=f"Level {lvl}",
            value=f"`{bar}`\n" + t(lang, "profile.level_progress", remaining=fmt(remaining)),
            inline=False
        )

        embed.add_field(
            name=t(lang, "profile.field_activity"),
            value=t(lang, "profile.field_activity_val", voice_desc=voice_desc, voice_mins=v_mins, chat_desc=chat_desc, chat_count=chat_count),
            inline=False,
        )

        # BLOK 2.5: Teman Terdekat (Voice Buddies)
        top_friends = await self.db.get_top_voice_friends(interaction.guild.id, member.id, limit=3)

        # Coba render Profile Bento Card (Hybrid + Auto-Fallback)
        rank_pos, total_members, _, _ = await self._get_rank_context(interaction.guild.id, member.id)
        days_joined = (discord.utils.utcnow() - member.joined_at).days if member.joined_at else 0
        v_hours, v_rem_mins = divmod(v_mins, 60)
        buddy_entries = []
        for f in (top_friends or []):
            f_member = interaction.guild.get_member(f['friend_id'])
            f_mins = f['together_voice_mins']
            f_dur = format_duration(f_mins, lang)
            buddy_entries.append({
                "name": f_member.display_name if f_member else f"User-{f['friend_id']}",
                "avatar_url": f_member.display_avatar.url if f_member else None,
                "duration": f_dur,
            })

        img_buf = await render_profile_bento(
            avatar_url=member.display_avatar.url,
            display_name=member.display_name,
            title_text=title_text,
            days_joined=days_joined,
            rank=rank_pos or 0,
            total_members=total_members or 0,
            level=lvl,
            current_xp=current,
            next_xp=needed if needed > 0 else 1,
            ratio=ratio,
            voice_hours=v_hours,
            voice_mins=v_rem_mins,
            chat_count=chat_count,
            voice_buddies=buddy_entries,
            badges=badges or [],
            lang=lang,
        )
        if img_buf is not None:
            await interaction.followup.send(file=discord.File(img_buf, filename="profile_bento.png"))
            return

        if top_friends:
            medals = ["🥇", "🥈", "🥉"]
            lines = []
            for i, f in enumerate(top_friends):
                dur_str = format_duration(f['together_voice_mins'], lang)
                medal = medals[i] if i < len(medals) else f"#{i+1}"
                lines.append(f"{medal} <@{f['friend_id']}> — `{t(lang, 'profile.friend_together', duration=dur_str)}`")
            friends_val = "\n".join(lines)
        else:
            friends_val = t(lang, "profile.friends_empty")

        embed.add_field(
            name=t(lang, "profile.field_friends"),
            value=friends_val,
            inline=False,
        )

        # BLOK 3: Milestone & Badge
        if badges:
            BADGE_NAMES = {
                "badge_echo_mark": "Echo Mark (Voice I)",
                "badge_sound_sigil": "Sound Sigil (Voice II)",
                "badge_unbroken_seal": "Unbroken Seal (Streak)",
                "badge_voice_order": "Voice of Order (Weekly)",
                "badge_resonant_path": "Resonant Path (Level 10)",
                "badge_quiet_anchor": "Quiet Anchor (3000m)",
                "badge_steady_flame": "Steady Flame (30 Days)",
                "badge_common_path": "Common Path (4 Weeks)",
                "badge_still_here": "Still Here (1 Year)"
            }
            
            badge_list = []
            for b in badges[:5]: 
                icon = self.BADGE_ICONS.get(b, t(lang, "profile.badge_fallback"))
                name = BADGE_NAMES.get(b, b.replace("_", " ").title())
                badge_list.append(f"{icon} **{name}**")
            
            milestone_str = "\n".join(badge_list)
        else:
            milestone_str = t(lang, "profile.badges_empty")
            
        embed.add_field(name=t(lang, "profile.field_badges"), value=milestone_str, inline=False)
        embed.add_field(name=t(lang, "profile.field_active_title"), value=title_text, inline=False)

        embed.set_footer(text=t(lang, "profile.profile_footer"))

        await interaction.followup.send(embed=embed)

    @title_group.command(name="list", description="Lihat koleksi title yang sudah dibuka.")
    async def title_list(self, interaction: discord.Interaction):
        if interaction.guild is None:
            return await send_interaction_error(interaction, t("en", "common.guild_only"))
        lang = await get_context_language(self.db, interaction.guild.id)
        active_title, _, titles_owned = await self.db.get_user_gamification_profile(interaction.user.id, interaction.guild.id)
        
        if not titles_owned:
            return await interaction.response.send_message(
                t(lang, "profile.title_none_owned"),
                ephemeral=True,
            )
            
        if active_title:
            active_meta = TITLE_META.get(active_title)
            active_name = active_meta['name'] if active_meta else active_title.replace("title_", "").replace("_", " ").title()
        else:
            active_name = t(lang, "profile.title_none_active")

        desc = t(lang, "profile.title_list_header", active=active_name)
        for t_id in titles_owned:
            # [FIX] Ambil dari TITLE_META
            meta = TITLE_META.get(t_id)
            if meta:
                localized_desc = t(lang, f"profile.titles.{t_id}")
                title_desc = meta['desc'] if localized_desc == f"profile.titles.{t_id}" else localized_desc
                desc += f"**{meta['name']}** — *{title_desc}*\n"
            else:
                # Fallback aman jika title lama
                clean_name = t_id.replace("title_", "").replace("_", " ").title()
                desc += f"**{clean_name}**\n"
            
        embed = discord.Embed(title=t(lang, "profile.title_list_embed_title"), description=desc, color=discord.Color.green())
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @title_group.command(name="select", description="Pasang Title agar muncul di sebelah namamu.")
    async def title_select(self, interaction: discord.Interaction):
        # [FIX 1] Defer di awal (Ephemeral karena ini menu pribadi)
        await interaction.response.defer(ephemeral=True)
        if interaction.guild is None:
            return await interaction.followup.send(t("en", "common.guild_only"), ephemeral=True)

        lang = await get_context_language(self.db, interaction.guild.id)

        # 1. Ambil data title user
        active_title, _, titles_owned = await self.db.get_user_gamification_profile(interaction.user.id, interaction.guild.id)
        
        if not titles_owned:
            # Pakai followup karena sudah defer
             return await interaction.followup.send(
                 t(lang, "profile.title_none_owned_select"),
                 ephemeral=True,
             )
         
        # 2. Tampilkan Dropdown Menu
        # [FIX 2] Hapus parameter 'self.TITLE_NAMES'. Cukup passing DB dan Titles.
        if active_title:
            active_meta = TITLE_META.get(active_title)
            active_name = active_meta['name'] if active_meta else active_title.replace("title_", "").replace("_", " ").title()
        else:
            active_name = t(lang, "profile.title_none_active")

        view = TitleView(self.db, titles_owned, interaction.user.id, lang=lang)
        await interaction.followup.send(
            t(lang, "profile.title_select_prompt", active=active_name),
            view=view,
            ephemeral=True,
        )
        view.message = await interaction.original_response()

    @app_commands.command(name="leaderboard", description="Lihat 50 member dengan XP tertinggi di server.")
    async def leaderboard(self, interaction: discord.Interaction):
        await interaction.response.defer() # Defer karena query mungkin agak berat
        if interaction.guild is None:
            return await interaction.followup.send(t("en", "common.guild_only"), ephemeral=True)

        lang = await get_context_language(self.db, interaction.guild.id)

        # 1. Ambil Top 50 Data (XP Descending)
        # Kita ambil total_voice_mins juga sesuai request
        query = """
            SELECT user_id, xp, level, total_voice_mins 
            FROM users 
            WHERE guild_id = ? 
            ORDER BY xp DESC 
            LIMIT 50
        """
        rows = await self.db.fetch_all(query, (interaction.guild.id,))

        if not rows:
            return await interaction.followup.send(
                t(lang, "profile.lb_empty")
            )

        # 2. Proses Data (Resolve Nama User)
        # Kita lakukan resolve nama di sini agar pagination (View) tidak perlu fetch user lagi (lemot)
        processed_data = []
        for row in rows:
            member = interaction.guild.get_member(row['user_id'])
            # Fallback jika member sudah keluar server
            name = member.display_name if member else f"User-{row['user_id']}"
            
            processed_data.append({
                "name": name,
                "level": row['level'],
                "xp": row['xp'],
                "total_voice_mins": row['total_voice_mins']
            })

        # 3. Tampilkan View Pagination
        view = LeaderboardView(processed_data, interaction.user.id, lang=lang)
        embed = view.create_embed()
        
        await interaction.followup.send(embed=embed, view=view)
        view.message = await interaction.original_response()

    @app_commands.command(name="level", description="Lihat level saat ini dan XP yang masih dibutuhkan.")
    @app_commands.describe(member="Pilih member untuk melihat level dan sisa XP-nya.")
    async def level(self, interaction: discord.Interaction, member: discord.Member | None = None):
        if interaction.guild is None:
            return await send_interaction_error(interaction, t("en", "common.guild_only"))

        lang = await get_context_language(self.db, interaction.guild.id)
        target = member or interaction.user
        is_self = (target.id == interaction.user.id)

        user_data = await self.db.get_user_data(target.id, interaction.guild.id)
        lvl = user_data['level']
        xp = user_data['xp']
        
        # Hitung target
        next_limit = xp_for_next_level(lvl)
        
        # [FIX 1] Cegah nilai negatif dengan max(0, ...)
        remaining = max(0, next_limit - xp)

        # Helper format angka
        def fmt(n): return f"{n:,}".replace(",", ".") if lang == "id" else f"{n:,}"

        # [FIX 2] Cukup cek lvl == 0 (Defensive: abaikan jika ada sisa XP nyasar)
        if lvl == 0:
            if is_self:
                msg = t(lang, "profile.level0_self")
            else:
                msg = t(lang, "profile.level0_other", name=target.display_name)
        else:
            if is_self:
                msg = t(lang, "profile.level_self", level=lvl, xp=fmt(xp), remaining=fmt(remaining))
            else:
                msg = t(lang, "profile.level_other", level=lvl, name=target.display_name, xp=fmt(xp), remaining=fmt(remaining))

        await interaction.response.send_message(content=msg, ephemeral=is_self)

        

    # Helper untuk menghitung Ranking & Neighbors
    async def _get_rank_context(self, guild_id, user_id):
        # Ambil semua user di guild, urutkan by XP tertinggi
        # (Untuk skala ribuan member, ini masih sangat cepat di SQLite)
        all_users = await self.db.fetch_all(
            "SELECT user_id, xp, level FROM users WHERE guild_id = ? ORDER BY xp DESC",
            (guild_id,)
        )
        
        # Cari index user kita
        rank = -1
        user_data = None
        
        for i, row in enumerate(all_users):
            if row['user_id'] == user_id:
                rank = i + 1 # Rank mulai dari 1
                user_data = row
                break
        
        if rank == -1: return None, None, [], []

        # Ambil tetangga (Neighbors)
        # Di atas kita (index lebih kecil)
        start_above = max(0, rank - 4) # Ambil 3 orang di atas
        above_rows = all_users[start_above : rank-1]
        
        # Di bawah kita (index lebih besar)
        below_rows = all_users[rank : rank + 3] # Ambil 3 orang di bawah

        return rank, len(all_users), above_rows, below_rows

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        logger = getattr(self.bot, "logger", None)
        if logger:
            logger.error("PROFILE_COMMAND_FAIL", "Profil atau leaderboard tidak dapat dimuat", error_obj=error, guild_id=interaction.guild_id)
        lang = await get_context_language(self.db, interaction.guild_id)
        await send_interaction_error(interaction, t(lang, "profile.command_error"))

class TitleSelect(discord.ui.Select):
    def __init__(self, db, titles_owned, lang: str = "id"): 
        # [FIX 3] Hapus parameter title_map, kita pakai TITLE_META global
        self.db = db
        self.lang = lang
        
        options = []
        # Opsi Default
        options.append(discord.SelectOption(
            label=t(lang, "profile.title_remove_label"),
            value="none",
            description=t(lang, "profile.title_remove_desc"),
        ))
        
        for t_id in titles_owned:
            # [FIX 4] Ambil nama cantik dari TITLE_META (Imported from utils)
            meta = TITLE_META.get(t_id)
            
            if meta:
                label_name = meta['name']
                localized_desc = t(lang, f"profile.titles.{t_id}")
                desc = meta['desc'] if localized_desc == f"profile.titles.{t_id}" else localized_desc
            else:
                # Fallback aman jika title ID tidak dikenali
                label_name = t_id.replace("title_", "").replace("_", " ").title()
                desc = t(lang, "profile.title_legacy_desc")

            options.append(discord.SelectOption(
                label=label_name, 
                value=t_id, 
                description=desc[:100] # Limit deskripsi Discord max 100 char
            ))

        super().__init__(placeholder=t(lang, "profile.title_select_placeholder"), min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction):
        # Value 'none' artinya copot title
        new_title = self.values[0] if self.values[0] != "none" else None
        
        await self.db.set_active_title(interaction.user.id, interaction.guild.id, new_title)
        
        # Feedback (Ambil nama cantik lagi untuk konfirmasi)
        if new_title:
            meta = TITLE_META.get(new_title)
            display_name = meta['name'] if meta else new_title
            msg = t(self.lang, "profile.title_changed", name=display_name)
        else:
            msg = t(self.lang, "profile.title_cleared")

        if self.view:
            self.view.stop()

        await interaction.response.edit_message(content=msg, view=None)

class TitleView(ExecutorView):
    def __init__(self, db, titles_owned, author_id, lang: str = "id"):
        super().__init__(author_id=author_id, timeout=60, lang=lang)
        self.add_item(TitleSelect(db, titles_owned, lang=lang))

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True

        if self.message:
            try:
                await self.message.edit(
                    content=t(self.lang, "profile.title_timeout"),
                    view=self,
                )
            except (discord.NotFound, discord.HTTPException):
                pass

class LeaderboardView(discord.ui.View):
    def __init__(self, data, interaction_user_id, lang: str = "id"):
        super().__init__(timeout=60)
        self.data = data
        self.per_page = 10
        self.current_page = 0
        self.total_pages = (len(data) - 1) // self.per_page + 1
        self.interaction_user_id = interaction_user_id
        self.lang = lang
        self.prev_btn.label = t(lang, "profile.lb_btn_prev")
        self.next_btn.label = t(lang, "profile.lb_btn_next")
        
        # [FIX RED 1] Simpan referensi pesan buat edit saat timeout
        self.message = None 
        self.update_buttons()

    def update_buttons(self):
        self.prev_btn.disabled = (self.current_page == 0)
        self.next_btn.disabled = (self.current_page == self.total_pages - 1)

    def _truncate_text(self, text, max_len):
        """[FIX ORANGE 2] Helper untuk potong nama dengan aman."""
        if len(text) <= max_len:
            return text
        return text[:max_len-1] + "…"

    def _format_number(self, num):
        """[FIX ORANGE 3] Helper format angka besar biar tabel gak geser."""
        s = f"{num:,}"
        if len(s) > 8: # Jika lebih dari 99,999,999 (8 digit + koma)
            # Format jadi 1.2M
            return f"{num/1000000:.1f}M"
        return s

    def create_embed(self):
        start = self.current_page * self.per_page
        end = start + self.per_page
        page_data = self.data[start:end]

        table_str = ""
        
        for i, row in enumerate(page_data):
            rank = start + i + 1
            
            name = self._truncate_text(row['name'], 16)
            xp_str = self._format_number(row['xp'])
            
            lvl = row['level']
            voice = row['total_voice_mins']
            voice_str = format_duration(voice, self.lang)

            # Icon Rank
            if rank == 1: r_icon = "🥇"
            elif rank == 2: r_icon = "🥈"
            elif rank == 3: r_icon = "🥉"
            else: r_icon = f"#{rank:<2}"

            table_str += f"{r_icon} **{name}** — Lv {lvl} · {xp_str} XP · {voice_str} voice\n"

        embed = discord.Embed(
            title=t(self.lang, "profile.lb_title"),
            description=table_str,
            color=discord.Color.gold()
        )
        embed.set_footer(
            text=t(
                self.lang,
                "profile.lb_footer",
                page=self.current_page + 1,
                total_pages=self.total_pages,
                shown=len(page_data),
                total_members=len(self.data),
            )
        )
        return embed

    async def on_timeout(self):
        """[FIX RED 1] Handler saat waktu habis."""
        # Matikan semua tombol
        for child in self.children:
            child.disabled = True
        
        # Update pesan jika masih ada
        if self.message:
            try:
                embed = self.create_embed()
                embed.set_footer(text=t(self.lang, "profile.lb_timeout_footer"))
                await self.message.edit(embed=embed, view=self)
            except (discord.NotFound, discord.HTTPException):
                pass

    @discord.ui.button(label="Sebelumnya", style=discord.ButtonStyle.secondary)
    async def prev_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        # [FIX GREEN 3] Executor Lock (Udah bener, pertahankan)
        if interaction.user.id != self.interaction_user_id:
            return await interaction.response.send_message(
                t(self.lang, "profile.lb_other_user"),
                ephemeral=True,
            )
            
        self.current_page -= 1
        self.update_buttons()
        
        # [FIX RED 2] Guard Clause Interaction
        if not interaction.response.is_done():
            await interaction.response.edit_message(embed=self.create_embed(), view=self)

    @discord.ui.button(label="Selanjutnya", style=discord.ButtonStyle.secondary)
    async def next_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.interaction_user_id:
            return await interaction.response.send_message(
                t(self.lang, "profile.lb_other_user"),
                ephemeral=True,
            )

        self.current_page += 1
        self.update_buttons()
        
        if not interaction.response.is_done():
            await interaction.response.edit_message(embed=self.create_embed(), view=self)

async def setup(bot):
    await bot.add_cog(Profile(bot, bot.db))
