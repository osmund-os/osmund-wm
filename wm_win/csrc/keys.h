/*
 * Keyboard shortcut matching, free of Win32 so the same code is tested on every platform.
 *
 * The keyboard hook sees every key the user types. So: no allocation, no logging, nothing remembered
 * but which of our own keys are held, and every key that is not ours is passed on.
 */
#ifndef OSW_KEYS_H
#define OSW_KEYS_H

#include <stddef.h>
#include <stdint.h>
#include <string.h>

#define OSW_MOD_SHIFT 1u
#define OSW_MOD_CTRL  2u
#define OSW_MOD_ALT   4u
#define OSW_MOD_SUPER 8u

#define OSW_KEY_SWALLOW 1u /* do not pass the key on */
#define OSW_KEY_FIRE    2u /* run the shortcut; its index is in the upper 16 bits */

#define OSW_KEYS_MAX 512u

typedef struct { uint32_t mods, vk, repeat; } osw_combo;

typedef struct {
    osw_combo combo[OSW_KEYS_MAX];
    uint32_t count;
    uint32_t win_keys;       /* bit 0 left, bit 1 right */
    uint32_t win_time;
    uint32_t paused_from, paused_ms;
    uint64_t swallowed[4];   /* our keys that are down, so their release is kept from apps too */
} osw_keys;

static int osw_bit(const uint64_t *b, uint32_t vk) { return vk < 256u && ((b[vk >> 6] >> (vk & 63u)) & 1u); }

/* Keys Windows keeps for security, and keys that are only modifiers. */
static int osw_key_reserved(uint32_t mods, uint32_t vk) {
    if (vk == 0x2Eu && (mods & OSW_MOD_CTRL) && (mods & OSW_MOD_ALT)) return 1; /* Ctrl+Alt+Del */
    if (vk == 'L' && mods == OSW_MOD_SUPER) return 1;                           /* Win+L locks the PC */
    return vk == 0u || vk == 0x5Bu || vk == 0x5Cu || (vk >= 0x10u && vk <= 0x12u) || (vk >= 0xA0u && vk <= 0xA5u);
}

/* Without Win, Ctrl or Alt, only keys that type nothing may be shortcuts, or typing would break. */
static int osw_combo_allowed(uint32_t mods, uint32_t vk) {
    if (vk > 255u || osw_key_reserved(mods, vk)) return 0;
    if (mods & (OSW_MOD_SUPER | OSW_MOD_CTRL | OSW_MOD_ALT)) return 1;
    return (vk >= 0x70u && vk <= 0x87u) || vk == 0x2Cu || vk == 0x13u || (vk >= 0xA6u && vk <= 0xB7u);
}

static uint32_t osw_keys_load(osw_keys *k, const uint32_t *mods, const uint32_t *vks, const uint32_t *repeat, size_t n) {
    uint32_t active = 0u;
    k->count = 0u;
    for (size_t i = 0; i < n && i < OSW_KEYS_MAX; i++) {
        int ok = osw_combo_allowed(mods[i], vks[i]);
        /* A refused entry keeps its place, so indexes stay those of the caller. */
        k->combo[i].mods = mods[i];
        k->combo[i].vk = ok ? vks[i] : 0u;
        k->combo[i].repeat = repeat[i];
        k->count++;
        active += ok ? 1u : 0u;
    }
    return active;
}

/* held: Shift, Ctrl and Alt as Windows reports them. win_down: whether a Win key is really down. */
static uint32_t osw_keys_step(osw_keys *k, uint32_t vk, uint32_t down, uint32_t held, uint32_t win_down, uint32_t now) {
    if (vk == 0x5Bu || vk == 0x5Cu) {
        uint32_t bit = vk == 0x5Bu ? 1u : 2u;
        if (down) { k->win_keys |= bit; k->win_time = now; } else { k->win_keys &= ~bit; }
        return 0u;
    }
    if (vk > 255u) return 0u;
    uint64_t *word = &k->swallowed[vk >> 6];
    uint64_t bit = (uint64_t)1 << (vk & 63u);
    if (!down) {
        if (!(*word & bit)) return 0u;
        *word &= ~bit;
        return OSW_KEY_SWALLOW;
    }
    /* The release of Win is never seen if it happened on the lock screen or a UAC prompt. */
    if (k->win_keys && !win_down && now - k->win_time > 200u) {
        k->win_keys = 0u;
        memset(k->swallowed, 0, sizeof(k->swallowed));
    }
    if (k->paused_ms) {
        if (now - k->paused_from < k->paused_ms) return 0u;
        k->paused_ms = 0u;
    }
    uint32_t mods = (held & 7u) | (k->win_keys ? OSW_MOD_SUPER : 0u);
    if (osw_key_reserved(mods, vk)) {
        if (vk == 'L') { k->win_keys = 0u; memset(k->swallowed, 0, sizeof(k->swallowed)); }
        return 0u;
    }
    /* Last one wins, as in the config file. */
    for (uint32_t i = k->count; i-- > 0u;) {
        if (k->combo[i].vk != vk || k->combo[i].mods != mods) continue;
        int again = osw_bit(k->swallowed, vk);
        *word |= bit;
        if (again && !k->combo[i].repeat) return OSW_KEY_SWALLOW;
        return OSW_KEY_SWALLOW | OSW_KEY_FIRE | (i << 16);
    }
    return 0u;
}

#endif
