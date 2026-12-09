# cogs/leveling.py
import discord
from discord.ext import commands, tasks
import time
import itertools
from datetime import datetime, timezone
from utils.badge_data import BADGE_ICONS, BADGE_META
from utils.i18n import get_context_language, t

class Leveling(commands.Cog):
    def __init__(self, bot, db):
        self.bot = bot
        self.db = db
        self.mute_tracker = {}
        self.failed_roles_cache = {} # [FIX] Ubah jadi Dict untuk simpan timestamp
        self.CACHE_TTL = 3600 # [FIX] TTL 1 Jam (3600 detik)
        self.friendship_buffer = {} # key: (guild_id, min_user_id, max_user_id) -> minutes
        self._friendship_flush_ticks = 0
        self.voice_heartbeat.start()

    def cog_unload(self):
        self.voice_heartbeat.cancel()
        if self.friendship_buffer:
            self.bot.loop.create_task(self.flush_friendships())

    # [FIX] Gantikan method voice_heartbeat yang lama dengan dua method ini:

    
    @tasks.loop(minutes=1.0)
    async def voice_heartbeat(self):
        """
        Loop utama dengan Exception Handling Global.
        Jika terjadi error, loop akan mencatat log tapi TIDAK AKAN MATI.
        """
        # 1. Guard: Pastikan bot sudah siap sebelum loop jalan
        if not self.bot.is_ready():
            return

        try:
            guild_pass_failed = False
            for guild in self.bot.guilds:
                # 2. Isolasi Error per Guild
                # Kita bungkus proses tiap guild agar error di Server A 
                # tidak menghentikan XP di Server B.
                try:
                    await self._process_guild_voice(guild)
                except Exception as e:
                    guild_pass_failed = True
                    self.bot.voice_health["guild_error"] += 1
                    # Log error spesifik guild, tapi loop lanjut ke guild berikutnya
                    self.bot.logger.error(
                        "VOICE_GUILD_FAIL", 
                        f"Gagal memproses voice untuk guild {guild.name}", 
                        error_obj=e,
                        guild_id=guild.id
                    )
            if not guild_pass_failed:
                self.bot.voice_health["last_heartbeat_at"] = datetime.now(timezone.utc).isoformat()

            # Flush friendship buffer setiap 5 menit (5 siklus) atau jika buffer >= 100 entri
            self._friendship_flush_ticks += 1
            if self._friendship_flush_ticks >= 5 or len(self.friendship_buffer) >= 100:
                await self.flush_friendships()
        except Exception as e:
            # 3. Catch-All Global
            # Jika error terjadi di level teratas (misal self.bot.guilds bermasalah)
            # Loop akan selamat dan mencoba lagi menit depan.
            self.bot.logger.error(
                "VOICE_LOOP_CRASH", 
                "Critical error pada voice heartbeat loop", 
                error_obj=e
            )

    async def flush_friendships(self):
        """Menyimpan data buffer kebersamaan voice (friendship) ke database secara batch."""
        if not self.friendship_buffer:
            self._friendship_flush_ticks = 0
            return

        try:
            items = list(self.friendship_buffer.items())
            self.friendship_buffer.clear()
            self._friendship_flush_ticks = 0
            now = time.time()
            batch = [(gid, u1, u2, mins, now) for (gid, u1, u2), mins in items]
            await self.db.record_co_presence_batch(batch)
        except Exception as e:
            self.bot.logger.error("FRIENDSHIP_FLUSH_FAIL", "Gagal flush friendship buffer", error_obj=e)

    

    async def _process_guild_voice(self, guild):
        """
        Helper method untuk memproses satu guild.
        Memisahkan logic agar kode lebih bersih dan terisolasi.
        """
        # Ambil config (Bisa error DB Timeout disini, makanya perlu try-except di atas)
        config = await self.db.get_guild_config(guild.id)
        if not config:
            return

        # Iterasi Voice Channel
        for vc in guild.voice_channels:
            # Filter member aktif
            # [Safe Access] Kita gunakan list comprehension yang aman
            active_members = []
            for m in vc.members:
                if m.bot:
                    self.bot.voice_health["self_deaf_or_bot"] += 1
                    continue
                
                # [FIX SENIOR] Guard attribute access untuk mencegah crash
                # Jika member disconnect tepat saat loop jalan, m.voice bisa None
                if not m.voice:
                    self.bot.voice_health["self_deaf_or_bot"] += 1
                    continue
                if m.voice.self_deaf:
                    self.bot.voice_health["self_deaf_or_bot"] += 1
                    continue
                
                active_members.append(m)

            if len(active_members) < config['min_members_voice']:
                self.bot.voice_health["below_min_members"] += len(active_members)
                continue

            # Proses XP per Member
            credited_members = []
            for member in active_members:
                try:
                    # Cek eligibility (DB Call)
                    filters = await self.db.get_filters(guild.id)
                    if not await self.db.is_channel_allowed(guild.id, vc.id):
                        self.bot.voice_health["channel_filter"] += 1
                        continue
                    role_blacklist = {f['target_id'] for f in filters if f['type'] == 'role' and f['category'] == 'exclude'}
                    role_whitelist = {f['target_id'] for f in filters if f['type'] == 'role' and f['category'] == 'allow'}
                    member_roles = {role.id for role in member.roles}
                    if member_roles & role_blacklist or (role_whitelist and not member_roles & role_whitelist):
                        self.bot.voice_health["role_filter"] += 1
                        continue

                    if await self.process_voice_xp(member, config):
                        credited_members.append(member)
                    
                except Exception as e:
                    # [Fail-Soft per Member]
                    # Jika 1 member error, member lain di channel yang sama TETAP dapat XP
                    self.bot.logger.error(
                        "VOICE_MEMBER_FAIL",
                        f"Gagal add XP untuk {member.name}",
                        error_obj=e,
                        guild_id=guild.id
                    )
                    self.bot.voice_health["member_error"] += 1

            # Catat co-presence untuk pasangan teman jika kapasitas room wajar (2 s.d. 10 member)
            if 2 <= len(credited_members) <= 10:
                for m1, m2 in itertools.combinations(credited_members, 2):
                    pair = (guild.id, min(m1.id, m2.id), max(m1.id, m2.id))
                    self.friendship_buffer[pair] = self.friendship_buffer.get(pair, 0) + 1


    async def process_voice_xp(self, member, config):
        key = (member.guild.id, member.id)
        is_muted = member.voice.self_mute or member.voice.mute

        if is_muted:
            self.mute_tracker[key] = self.mute_tracker.get(key, 0) + 1
            if self.mute_tracker[key] > 5:
                self.bot.voice_health["muted_limit"] += 1
                return False
        else:
            self.mute_tracker[key] = 0
            
        minutes = 1 
        xp_gain = minutes * config['voice_xp_val']

        result = await self.db.add_voice_time(
            member.id,
            member.guild.id,
            minutes,
            config['voice_xp_val']
        )
        
        self.bot.stats_buffer['voice_xp_events'] += 1
        self.bot.stats_buffer['voice_minutes'] += minutes
        self.bot.voice_health['committed_voice_events'] += 1

        self.bot.loop.create_task(self._try_send_global_intro(member))

        if result['new_level'] > result['old_level']:
            await self.handle_level_up(member, result['old_level'], result['new_level'])

        # 1. Update Streak & Ambil Data Terbaru
        streak_now = await self.db.update_voice_streak(member.id, member.guild.id)
        user_data = await self.db.get_user_data(member.id, member.guild.id) 
        total_mins = user_data['total_voice_mins']
        old_total_mins = total_mins - minutes

        # [HELPER BARU] Fungsi Notifikasi "Jiromi Style"
        # (Fungsi send_achiev_msg yang lama SUDAH DIHAPUS karena tidak dipakai)
        async def send_badge_notification(badge_id, extra_title=None):
            # Cek Config Channel
            if not config['announce_channel_id']: return
            channel = member.guild.get_channel(config['announce_channel_id'])
            if not channel: return
            if not channel.permissions_for(member.guild.me).send_messages: return

            lang = await get_context_language(self.db, member.guild.id)

            # Ambil Data dari Source of Truth
            icon = BADGE_ICONS.get(badge_id, "🏅")
            meta = BADGE_META.get(badge_id, {"name": t(lang, "leveling.badges.unknown_name"), "short_desc": t(lang, "leveling.badges.unknown_desc")})

            short_key = f"leveling.badges.items.{badge_id}.short_desc"
            short_desc = t(lang, short_key)
            if short_desc == short_key:
                short_desc = meta["short_desc"]

            # Rakit Pesan (Bisikan, bukan Teriak)
            lines = [
                f"{icon} **{meta['name']}**",
                f"{member.mention} — {short_desc}" 
            ]

            if "detail" in meta:
                detail_key = f"leveling.badges.items.{badge_id}.detail"
                detail_txt = t(lang, detail_key)
                if detail_txt == detail_key:
                    detail_txt = meta["detail"]
                lines.append(f"*{detail_txt}*") 
            
            if extra_title:
                lines.append(f"\n{t(lang, 'leveling.badges.unlocked_title', title=extra_title)}") 

            try:
                await channel.send("\n".join(lines))
            except Exception as e:
                
                self.bot.logger.error(
                    "BADGE_NOTIFY_FAIL",
                    f"Gagal kirim notif badge {badge_id}",
                    error_obj=e
                )


        if total_mins >= 1:
            if await self.db.unlock_badge(member.id, member.guild.id, "badge_echo_mark"):
                await self.db.unlock_title(member.id, member.guild.id, "title_echo_bearer")
                await send_badge_notification("badge_echo_mark", extra_title="Echo Bearer")

        if total_mins >= 1000:
            if await self.db.unlock_badge(member.id, member.guild.id, "badge_sound_sigil"):
                await send_badge_notification("badge_sound_sigil")

        if streak_now >= 7:
            if await self.db.unlock_badge(member.id, member.guild.id, "badge_unbroken_seal"):
                await self.db.unlock_title(member.id, member.guild.id, "title_unbroken")
                await send_badge_notification("badge_unbroken_seal", extra_title="Unbroken")

        if old_total_mins < 3000 <= total_mins:
            if await self.db.unlock_badge(member.id, member.guild.id, "badge_quiet_anchor"):
                await self.db.unlock_title(member.id, member.guild.id, "title_waykeeper")
                await send_badge_notification("badge_quiet_anchor", extra_title="Waykeeper")

        old_streak = streak_now - 1
        if old_streak < 30 <= streak_now: 
            if await self.db.unlock_badge(member.id, member.guild.id, "badge_steady_flame"):
                await self.db.unlock_title(member.id, member.guild.id, "title_the_steady")
                await send_badge_notification("badge_steady_flame", extra_title="The Steady")

        return True



    
    @commands.Cog.listener()
    async def on_message(self, message):
        if message.author.bot or not message.guild:
            return

        if not await self.db.is_eligible(message.author, message.channel):
            return

        user_data = await self.db.get_user_data(
            message.author.id,
            message.guild.id
        )

        if time.time() - user_data['last_chat_ts'] < 10:
            return

        if len(message.content) < 8:
            return

        config = await self.db.get_guild_config(message.guild.id)
        result = await self.db.add_chat_xp(
            message.author.id,
            message.guild.id,
            config['chat_xp_val']
        )
        self.bot.stats_buffer['chat_xp_events'] += 1
        
        self.bot.loop.create_task(self._try_send_global_intro(message.author))

        if result['new_level'] > result['old_level']:
            # [FIX] Pass old_level juga
            await self.handle_level_up(message.author, result['old_level'], result['new_level'])
            

    # Di dalam cogs/leveling.py -> handle_level_up()

    async def handle_level_up(self, member, old_level, new_level):
        config = await self.db.get_guild_config(member.guild.id)
        mode = config['announcement_mode'] if config else 'balanced' 

        reward_role = await self.check_role_rewards(member, new_level) 
        
        if old_level < 10 <= new_level:
            if await self.db.unlock_badge(member.id, member.guild.id, "badge_resonant_path"):
                 await self.db.unlock_title(member.id, member.guild.id, "title_resonant_knight")

        if mode == "quiet":
            return # Tidak ada pengumuman sama sekali

        if mode == "balanced":
            # Hanya umumkan jika ada role baru yang didapat dari check_role_rewards di atas
            if reward_role:
                await self.handle_announcement(member, new_level, reward_role)
            return

        if mode == "loud":
            # Umumkan setiap naik level, baik ada role maupun tidak
            await self.handle_announcement(member, new_level, reward_role)

    async def check_role_rewards(self, member, level):
        rewards = await self.db.fetch_all(
            "SELECT level_required, role_id FROM rewards "
            "WHERE guild_id = ? ORDER BY level_required ASC",
            (member.guild.id,)
        )
        
        latest_role = None
        for row in rewards:
            if level >= row['level_required']:
                role_id = row['role_id']
                role = member.guild.get_role(role_id)
                
                if not role: 
                    continue
                
                cache_key = (member.guild.id, member.id, role_id)
                if cache_key in self.failed_roles_cache:
                    last_failure_time = self.failed_roles_cache[cache_key]
                    
                    if time.time() - last_failure_time < self.CACHE_TTL:
                        continue
                    else:
                        # Jika sudah lebih dari 1 jam, hapus dari cache & coba lagi (Retry)
                        del self.failed_roles_cache[cache_key]

                if role and role not in member.roles:
                    try:
                        await member.add_roles(role, reason="Presence Reward")
                        latest_role = role
                        # Jika sukses, hapus dari cache kegagalan (kalau ada)
                        self.failed_roles_cache.pop((member.guild.id, member.id, role_id), None)
                        
                    except discord.Forbidden:
                        self.failed_roles_cache[(member.guild.id, member.id, role_id)] = time.time()
                        
                        self.bot.logger.error(
                            "ROLE_GRANT_FAIL",
                            f"Izin ditolak memberi role {role.name}. Retry dalam 1 jam.",
                            guild_id=member.guild.id,
                            user_id=member.id
                        )
                    except Exception as e:
                        self.bot.logger.error(
                            "ROLE_REWARD_BUG",
                            "Error tak terduga saat memberi reward",
                            error_obj=e,
                            guild_id=member.guild.id,
                            user_id=member.id
                        )

        return latest_role

    async def handle_announcement(self, member, level, new_role):
        config = await self.db.get_guild_config(member.guild.id)
        if not config or not config['announce_channel_id']:
            return

        channel = member.guild.get_channel(config['announce_channel_id'])
        if not channel:
            return
        
        # Cek Permission Bot di channel tersebut
        # (Penting agar tidak error jika bot tidak bisa kirim embed)
        perms = channel.permissions_for(member.guild.me)
        if not perms.send_messages:
            return

        # --- LOGIKA PESAN SPESIAL ---
        lang = await get_context_language(self.db, member.guild.id)
        
        # KONDISI 1: DAPAT ROLE (Spesial / Mewah)
        # Ini akan jalan di mode 'Balanced' DAN 'Loud' saat user dapat role.
        if new_role:
            embed = discord.Embed(
                title=t(lang, "leveling.announcement.role_title"),
                description=t(lang, "leveling.announcement.role_description", member=member.mention, level=level, role=new_role.mention),
                color=discord.Color.gold() # Warna Emas agar terasa premium
            )
            embed.set_thumbnail(url=member.display_avatar.url)
            embed.set_footer(text=t(lang, "leveling.announcement.role_footer"))
            
            try:
                # Kirim dengan mention user di luar embed agar notif masuk
                await channel.send(content=member.mention, embed=embed)
            except discord.Forbidden:
                # Fallback jika bot tidak punya izin embed
                await channel.send(t(lang, "leveling.announcement.role_fallback", member=member.mention, level=level, role_name=new_role.name))

        # KONDISI 2: LEVEL UP BIASA (Standar)
        # Ini hanya jalan di mode 'Loud' saat user naik level tapi TIDAK dapat role.
        else:
            # Pesan teks simple agar tidak spam visual
            msg = t(lang, "leveling.announcement.loud", member=member.mention, level=level)
            await channel.send(msg)

    @voice_heartbeat.before_loop
    async def before_voice_heartbeat(self):
        await self.bot.wait_until_ready()

    
    async def _try_send_global_intro(self, member):
        """
        Logika tunggal untuk mengirim pesan perkenalan global.
        Rules: 1x seumur hidup, via DM, Fail Silent.
        """
        # 1. Cek Database (Cepat & Ringan)
        if not await self.db.should_send_global_intro(member.id):
            return

        # 2. Siapkan Pesan (Sesuai Blueprint Senior)
        lang = await get_context_language(self.db, member.guild.id)
        embed = discord.Embed(
            title=t(lang, "leveling.intro.title"),
            description=t(lang, "leveling.intro.description", name=member.name),
            color=discord.Color.from_rgb(240, 240, 240) # Warna netral/lembut (sesuai selera)
        )
        # Footer context (Penting agar user tau trigger-nya)
        embed.set_footer(text=t(lang, "leveling.intro.footer", guild_name=member.guild.name))

        # 3. Kirim DM (Fail Silent)
        try:
            await member.send(embed=embed)
            
            # 4. Tandai di DB (Hanya jika DM sukses terkirim)
            await self.db.mark_global_intro_seen(member.id)
            
            # Log audit kecil (Opsional, buat debug admin aja)
            self.bot.logger.info("GLOBAL_INTRO", f"Sent global intro to {member.name} ({member.id})")
            
        except discord.Forbidden:
            # User tutup DM -> Tandai SUDAH dilihat agar bot tidak mencoba terus-menerus
            # (Sesuai prinsip: Fail Silent & No Retry Spam)
            await self.db.mark_global_intro_seen(member.id)
        except Exception:
            pass # Error lain abaikan saja

    # [FIX FINAL] Global Task Error Handler
    @voice_heartbeat.error
    async def voice_heartbeat_error(self, error):
        self.bot.logger.error(
            "VOICE_LOOP_CRASH", 
            "Voice XP loop mati total (Critical)", 
            error_obj=error
        )


    
# Ganti fungsi setup di bagian paling bawah cogs/leveling.py
async def setup(bot):
    # bot.db sudah diinisialisasi di main.py, jadi kita bisa langsung memakainya
    await bot.add_cog(Leveling(bot, bot.db))
