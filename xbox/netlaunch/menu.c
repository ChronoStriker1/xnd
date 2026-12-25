#include <SDL.h>
#include <SDL_ttf.h>
#include <ctype.h>
#include <fileapi.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <xboxkrnl/xboxkrnl.h>
#include <usbh_lib.h>

#include "../netdisk/netdisk.h"
#include "menu.h"

#define CATALOG_MAGIC 0x31434C4Eu
#define CHEATS_MAGIC 0x31484358u
#define CHEAT_FLAG_XBE 1u
#define CHEAT_FLAG_MEM 2u
#define GAME_FLAG_COVER_TAG_MASK 0x7FFFFFF8u
#define GAME_FLAG_HAS_CHEATS 0x80000000u
#define MAX_CHEAT_MASKS 128
#define MAX_GENRES 48
#define MAX_SEARCH 32
#define CHEAT_ROWS 7
#define OPT_VISIBLE_ROWS 10
#define COVER_CACHE_DIR "D:\\covers"
#define SCREEN_W 640
#define SCREEN_H 480
#define MARGIN_X 36
#define HEADER_H 54
#define FOOTER_H 40
#define CONTENT_TOP 62
#define CONTENT_BOTTOM (SCREEN_H - FOOTER_H - 6)

#define LIST_X MARGIN_X
#define LIST_Y 66
#define LIST_W 232
#define ROW_H 25
#define LIST_ROWS 14
#define PANEL_X 290
#define COVER_SHOWN_W 140
#define COVER_SHOWN_H 198

#define GRID_COLS 4
#define GRID_ROWS 2
#define GRID_PAGE (GRID_COLS * GRID_ROWS)
#define GRID_CELL_W 136
#define GRID_CELL_H 150
#define GRID_GAP_X 8
#define GRID_GAP_Y 8
#define GRID_COVER_W 98
#define GRID_COVER_H 138

#define COMPACT_ROWS 13
#define COMPACT_ROW_H 25

#define MAX_CACHED_COVERS 36
#define MAX_FAVORITES 256
#define MAX_RECENTS 16
#define MAX_SUMMARY_LINES 96

#define REPEAT_DELAY_MS 360
#define REPEAT_SLOW_MS 95
#define REPEAT_MED_MS 45
#define REPEAT_FAST_MS 22
#define REPEAT_MAX_STEPS 8
#define COVER_DEBOUNCE_MS 120
#define COVER_TIMEOUT_MS 3000
#define JUMP_BADGE_MS 900

#define STICK_PRESS 14000
#define STICK_RELEASE 8000
#define TRIG_PRESS 12000
#define TRIG_RELEASE 6000

#define STATE_PATH "D:\\xnd_state.txt"

typedef struct __attribute__((packed)) {
    uint32_t magic;
    uint32_t count;
    uint32_t record_size;
    uint16_t cover_w;
    uint16_t cover_h;
} catalog_header_t;

typedef struct __attribute__((packed)) {
    uint32_t volume;
    uint32_t title_id;
    uint64_t size;
    uint32_t xbe_regions;
    uint32_t cover_bytes;
    char serial[16];
    char title[128];
    char region[48];
    char release_date[16];
    char developer[64];
    char publisher[64];
    char genre[64];
    char file[96];
    char summary[1024];
} game_record_t;

_Static_assert(sizeof(game_record_t) == 1544, "catalog record layout");

typedef struct __attribute__((packed)) {
    uint32_t magic;
    uint32_t count;
    uint32_t record_size;
    uint32_t op_count;
} cheat_header_t;

typedef struct __attribute__((packed)) {
    uint32_t flags;
    uint16_t mem_op_offset;
    uint16_t mem_op_count;
    char name[64];
    char description[184];
} cheat_record_t;

_Static_assert(sizeof(cheat_record_t) == 256, "cheat record layout");

typedef struct {
    uint32_t title_id;
    uint32_t mask;
} cheat_mask_entry_t;

typedef enum { VIEW_LIST = 0, VIEW_GRID = 1, VIEW_CAROUSEL = 2, VIEW_COMPACT = 3, VIEW_COUNT = 4 } view_mode_t;
typedef enum { SORT_TITLE = 0, SORT_DATE = 1, SORT_REGION = 2, SORT_GENRE = 3, SORT_SIZE = 4, SORT_COUNT = 5 } sort_mode_t;
typedef enum { FILTER_ALL = 0, FILTER_FAVORITES = 1, FILTER_RECENT = 2, FILTER_CHEATS = 3, FILTER_COUNT = 4 } filter_mode_t;
typedef enum { REG_ALL = 0, REG_NTSCU = 1, REG_NTSCJ = 2, REG_PAL = 3, REG_COUNT = 4 } region_filter_t;
typedef enum { OVERLAY_NONE = 0, OVERLAY_INFO = 1, OVERLAY_OPTIONS = 2, OVERLAY_CHEATS = 3, OVERLAY_SEARCH = 4 } overlay_mode_t;

enum {
    OPT_SEARCH = 0,
    OPT_CHEATS,
    OPT_VNIC,
    OPT_VIEW,
    OPT_SORT,
    OPT_FILTER,
    OPT_REGION,
    OPT_GENRE,
    OPT_LETTER,
    OPT_TIMEOUT,
    OPT_DISCOVER,
    OPT_RELOAD,
    OPT_RESET,
    OPT_UNLOAD,
    OPT_DASHBOARD,
    OPT_COUNT,
};

typedef struct {
    netdisk_t *module;
    uint8_t *catalog_buf;
    game_record_t *games;
    uint32_t count;
    uint16_t cover_w, cover_h;
    SDL_Surface **covers;
    uint32_t *cover_lru;
    uint8_t *cover_failed;
    uint32_t lru_clock;
    uint32_t cached_covers;
    bool cover_cache_ready;

    int *visible;
    int visible_count;
    int selected;
    int top;

    view_mode_t view;
    sort_mode_t sort;
    filter_mode_t filter;
    region_filter_t region_filter;
    int genre_filter; // 0 = All, 1..genre_count
    char genres[MAX_GENRES][32];
    int genre_count;
    int letter_filter; // 0 = All, 1 = '#', 2..27 = 'A'..'Z'
    char search[MAX_SEARCH];
    int kb_col;
    int kb_row;
    uint32_t timeout_s;

    overlay_mode_t overlay;
    int option_sel;
    int option_top;
    int info_scroll;
    int info_max_scroll;

    uint32_t favorites[MAX_FAVORITES];
    int favorite_count;
    uint32_t recents[MAX_RECENTS];
    int recent_count;
    uint32_t vnic_off[MAX_FAVORITES];
    int vnic_off_count;
    bool global_vnic_off;
    uint32_t last_title_id;

    cheat_mask_entry_t cheat_masks[MAX_CHEAT_MASKS];
    int cheat_mask_count;
    uint8_t *cheat_buf;
    uint32_t cheat_vol;
    bool cheat_loaded;
    bool cheat_failed;
    cheat_record_t *cheat_records;
    uint32_t cheat_record_count;
    netdisk_cheat_op_t *cheat_ops;
    uint32_t cheat_op_count;
    int cheat_sel;
    int cheat_top;

    SDL_Surface *screen;
    TTF_Font *font;
    TTF_Font *small;
    TTF_Font *bold;
    TTF_Font *large;

    char server[32];
    bool catalog_ok;
    char status[128];
    char jump_badge[24];
    Uint32 jump_badge_until;
    Uint32 cover_ready_at;
    bool cover_pending;
} menu_t;

static const SDL_Color WHITE = {0xF2, 0xF2, 0xF2, 0xFF};
static const SDL_Color DIM = {0x9A, 0xA4, 0xAE, 0xFF};
static const SDL_Color MUTED = {0x68, 0x73, 0x7E, 0xFF};
static const SDL_Color ACCENT = {0x9B, 0xE5, 0x4A, 0xFF};
static const SDL_Color GOLD = {0xF5, 0xC8, 0x42, 0xFF};
static const SDL_Color DARK = {0x10, 0x14, 0x18, 0xFF};
static const SDL_Color BAR_BG = {0x1B, 0x23, 0x2B, 0xFF};
static const SDL_Color CARD_BG = {0x1E, 0x27, 0x30, 0xFF};
static const SDL_Color SEL_BG = {0x2D, 0x56, 0x18, 0xFF};
static const SDL_Color ROW_ALT = {0x15, 0x1B, 0x21, 0xFF};
static const SDL_Color BORDER_DIM = {0x32, 0x3D, 0x48, 0xFF};

static const char *VIEW_NAMES[VIEW_COUNT] = {"List", "Grid", "Carousel", "Compact"};
static const char *SORT_NAMES[SORT_COUNT] = {"Title (A-Z)", "Release Date", "Region", "Genre", "Size"};
static const char *FILTER_NAMES[FILTER_COUNT] = {"All", "Favorites", "Recent", "With Cheats"};
static const char *REGION_NAMES[REG_COUNT] = {"All", "NTSC-U", "NTSC-J", "PAL"};
static const uint32_t TIMEOUT_CHOICES[] = {60, 30, 120, 0};

static bool ascii_stristr(const char *hay, const char *needle)
{
    if (!needle || !needle[0]) {
        return true;
    }
    if (!hay || !hay[0]) {
        return false;
    }
    size_t nlen = strlen(needle);
    for (const char *p = hay; *p; p++) {
        size_t i = 0;
        while (i < nlen && p[i] && tolower((unsigned char)p[i]) == tolower((unsigned char)needle[i])) {
            i++;
        }
        if (i == nlen) {
            return true;
        }
    }
    return false;
}

static bool is_vnic_disabled(const menu_t *m, uint32_t title_id)
{
    if (!title_id) {
        return false;
    }
    for (int i = 0; i < m->vnic_off_count; i++) {
        if (m->vnic_off[i] == title_id) {
            return true;
        }
    }
    return false;
}

static void toggle_vnic_disabled(menu_t *m, uint32_t title_id)
{
    if (!title_id) {
        return;
    }
    for (int i = 0; i < m->vnic_off_count; i++) {
        if (m->vnic_off[i] == title_id) {
            memmove(&m->vnic_off[i], &m->vnic_off[i + 1], (size_t)(m->vnic_off_count - i - 1) * sizeof(uint32_t));
            m->vnic_off_count--;
            return;
        }
    }
    if (m->vnic_off_count < MAX_FAVORITES) {
        m->vnic_off[m->vnic_off_count++] = title_id;
    }
}

static uint32_t fnv1a_str(uint32_t h, const char *s)
{
    if (!s) {
        return h;
    }
    while (*s) {
        h ^= (uint8_t)*s++;
        h *= 16777619u;
    }
    return h;
}

static void cover_cache_path(const game_record_t *g, char *out, size_t n)
{
    uint32_t h = 2166136261u;
    h = fnv1a_str(h, g->file);
    h ^= g->title_id;
    h *= 16777619u;
    snprintf(out, n, COVER_CACHE_DIR "\\%08lX.bgr", (unsigned long)h);
}

static int ascii_icmp(const char *a, const char *b);

static void build_genre_list(menu_t *m)
{
    m->genre_count = 0;
    m->genre_filter = 0;
    for (uint32_t i = 0; i < m->count && m->genre_count < MAX_GENRES; i++) {
        const char *p = m->games[i].genre;
        while (p && *p && m->genre_count < MAX_GENRES) {
            while (*p == ' ' || *p == ',' || *p == '/') {
                p++;
            }
            if (!*p) {
                break;
            }
            char token[32];
            size_t len = 0;
            while (*p && *p != ',' && *p != '/' && len + 1 < sizeof token) {
                token[len++] = *p++;
            }
            while (len > 0 && token[len - 1] == ' ') {
                len--;
            }
            token[len] = 0;
            if (len == 0) {
                continue;
            }
            bool exists = false;
            for (int k = 0; k < m->genre_count; k++) {
                if (ascii_icmp(m->genres[k], token) == 0) {
                    exists = true;
                    break;
                }
            }
            if (!exists) {
                strncpy(m->genres[m->genre_count], token, sizeof m->genres[0] - 1);
                m->genres[m->genre_count][sizeof m->genres[0] - 1] = 0;
                m->genre_count++;
            }
        }
    }
    // Simple insertion sort of genres alphabetically
    for (int i = 1; i < m->genre_count; i++) {
        char key[32];
        memcpy(key, m->genres[i], sizeof key);
        int j = i - 1;
        while (j >= 0 && ascii_icmp(m->genres[j], key) > 0) {
            memcpy(m->genres[j + 1], m->genres[j], sizeof key);
            j--;
        }
        memcpy(m->genres[j + 1], key, sizeof key);
    }
}

static Uint32 rgb(SDL_Surface *s, SDL_Color c)
{
    return SDL_MapRGB(s->format, c.r, c.g, c.b);
}

static void fill_rect(SDL_Surface *s, int x, int y, int w, int h, SDL_Color c)
{
    SDL_Rect r = {x, y, w, h};
    SDL_FillRect(s, &r, rgb(s, c));
}

static void draw_border(SDL_Surface *s, int x, int y, int w, int h, int t, SDL_Color c)
{
    fill_rect(s, x, y, w, t, c);
    fill_rect(s, x, y + h - t, w, t, c);
    fill_rect(s, x, y, t, h, c);
    fill_rect(s, x + w - t, y, t, h, c);
}

static int text_width(TTF_Font *font, const char *text)
{
    if (!text || !text[0]) {
        return 0;
    }
    int w = 0;
    TTF_SizeUTF8(font, text, &w, NULL);
    return w;
}

static int draw_text(menu_t *m, TTF_Font *font, const char *text, int x, int y, SDL_Color color, int max_w)
{
    if (!text || !text[0] || max_w <= 0) {
        return 0;
    }
    SDL_Surface *s = TTF_RenderUTF8_Blended(font, text, color);
    if (!s) {
        return 0;
    }
    SDL_Rect src = {0, 0, s->w < max_w ? s->w : max_w, s->h};
    SDL_Rect dst = {x, y, 0, 0};
    SDL_BlitSurface(s, &src, m->screen, &dst);
    int h = s->h;
    SDL_FreeSurface(s);
    return h;
}

static int draw_text_centered(menu_t *m, TTF_Font *font, const char *text, int x, int y, int w, SDL_Color color)
{
    int tw = text_width(font, text);
    int dx = tw < w ? x + (w - tw) / 2 : x;
    return draw_text(m, font, text, dx, y, color, w);
}

static int wrap_lines(TTF_Font *font, const char *text, int max_w, char lines[][160], int max_lines)
{
    int count = 0;
    char line[160];
    size_t used = 0;
    const char *p = text ? text : "";
    while (*p && count < max_lines) {
        const char *word_end = p;
        while (*word_end && *word_end != ' ' && *word_end != '\n' && *word_end != '\r') {
            word_end++;
        }
        size_t word = (size_t)(word_end - p);
        if (word >= sizeof line - 2) {
            word = sizeof line - 2;
        }
        char candidate[160];
        int w = max_w + 1;
        if (used + word + 2 < sizeof candidate) {
            snprintf(candidate, sizeof candidate, "%.*s%s%.*s", (int)used, line, used ? " " : "", (int)word, p);
            TTF_SizeUTF8(font, candidate, &w, NULL);
        }
        if (w > max_w && used) {
            line[used] = 0;
            memcpy(lines[count++], line, used + 1);
            used = 0;
            continue;
        }
        if (used + word + 2 < sizeof line) {
            if (used) {
                line[used++] = ' ';
            }
            memcpy(line + used, p, word);
            used += word;
        }
        p = word_end;
        bool newline = (*p == '\n' || *p == '\r');
        while (*p == ' ' || *p == '\n' || *p == '\r') {
            p++;
        }
        if (newline && used && count < max_lines) {
            line[used] = 0;
            memcpy(lines[count++], line, used + 1);
            used = 0;
        }
    }
    if (used && count < max_lines) {
        line[used] = 0;
        memcpy(lines[count++], line, used + 1);
    }
    return count;
}

static int draw_wrapped(menu_t *m, TTF_Font *font, const char *text, int x, int y, int max_w, int max_y,
                        SDL_Color color)
{
    char lines[24][160];
    int n = wrap_lines(font, text, max_w, lines, 24);
    int line_h = TTF_FontLineSkip(font);
    for (int i = 0; i < n && y + line_h <= max_y; i++) {
        draw_text(m, font, lines[i], x, y, color, max_w);
        y += line_h;
    }
    return y;
}

static int ascii_icmp(const char *a, const char *b)
{
    while (*a && *b) {
        int ca = tolower((unsigned char)*a++);
        int cb = tolower((unsigned char)*b++);
        if (ca != cb) {
            return ca - cb;
        }
    }
    return tolower((unsigned char)*a) - tolower((unsigned char)*b);
}

static const char *sort_title_key(const char *title)
{
    if (tolower((unsigned char)title[0]) == 't' && tolower((unsigned char)title[1]) == 'h' &&
        tolower((unsigned char)title[2]) == 'e' && title[3] == ' ' && title[4]) {
        return title + 4;
    }
    return title;
}

static char title_letter(const char *title)
{
    const char *p = sort_title_key(title);
    while (*p && !isalnum((unsigned char)*p)) {
        p++;
    }
    if (isalpha((unsigned char)*p)) {
        return (char)toupper((unsigned char)*p);
    }
    return '#';
}

static void title_initials(const char *title, char out[4])
{
    int n = 0;
    bool word = true;
    for (const char *p = title; *p && n < 3; p++) {
        if (isalnum((unsigned char)*p)) {
            if (word) {
                out[n++] = (char)toupper((unsigned char)*p);
                word = false;
            }
        } else {
            word = true;
        }
    }
    if (n == 0) {
        out[n++] = '?';
    }
    out[n] = 0;
}

static void format_size(uint64_t bytes, char *out, size_t n)
{
    unsigned mib = (unsigned)(bytes >> 20);
    if (mib >= 1024) {
        snprintf(out, n, "%u.%u GB", mib / 1024, (mib % 1024) * 10 / 1024);
    } else {
        snprintf(out, n, "%u MB", mib);
    }
}

static bool is_favorite(const menu_t *m, uint32_t title_id)
{
    for (int i = 0; i < m->favorite_count; i++) {
        if (m->favorites[i] == title_id) {
            return true;
        }
    }
    return false;
}

static int recent_rank(const menu_t *m, uint32_t title_id)
{
    for (int i = 0; i < m->recent_count; i++) {
        if (m->recents[i] == title_id) {
            return i;
        }
    }
    return -1;
}

static void toggle_favorite(menu_t *m, uint32_t title_id)
{
    for (int i = 0; i < m->favorite_count; i++) {
        if (m->favorites[i] == title_id) {
            for (int j = i; j + 1 < m->favorite_count; j++) {
                m->favorites[j] = m->favorites[j + 1];
            }
            m->favorite_count--;
            return;
        }
    }
    if (m->favorite_count < MAX_FAVORITES) {
        m->favorites[m->favorite_count++] = title_id;
    }
}

static void record_recent(menu_t *m, uint32_t title_id)
{
    m->last_title_id = title_id;
    int pos = recent_rank(m, title_id);
    if (pos == 0) {
        return;
    }
    if (pos < 0) {
        pos = m->recent_count < MAX_RECENTS ? m->recent_count++ : MAX_RECENTS - 1;
    }
    for (int i = pos; i > 0; i--) {
        m->recents[i] = m->recents[i - 1];
    }
    m->recents[0] = title_id;
}

static uint32_t get_cheat_mask(const menu_t *m, uint32_t title_id)
{
    for (int i = 0; i < m->cheat_mask_count; i++) {
        if (m->cheat_masks[i].title_id == title_id) {
            return m->cheat_masks[i].mask;
        }
    }
    return 0;
}

static void set_cheat_mask(menu_t *m, uint32_t title_id, uint32_t mask)
{
    if (!title_id) {
        return;
    }
    for (int i = 0; i < m->cheat_mask_count; i++) {
        if (m->cheat_masks[i].title_id == title_id) {
            if (mask == 0) {
                for (int j = i; j + 1 < m->cheat_mask_count; j++) {
                    m->cheat_masks[j] = m->cheat_masks[j + 1];
                }
                m->cheat_mask_count--;
            } else {
                m->cheat_masks[i].mask = mask;
            }
            return;
        }
    }
    if (mask != 0 && m->cheat_mask_count < MAX_CHEAT_MASKS) {
        m->cheat_masks[m->cheat_mask_count].title_id = title_id;
        m->cheat_masks[m->cheat_mask_count].mask = mask;
        m->cheat_mask_count++;
    }
}

static int count_bits(uint32_t v)
{
    int n = 0;
    while (v) {
        n += (int)(v & 1u);
        v >>= 1;
    }
    return n;
}

static void load_state(menu_t *m)
{
    FILE *f = fopen(STATE_PATH, "r");
    if (!f) {
        return;
    }
    char line[128];
    while (fgets(line, sizeof line, f)) {
        line[strcspn(line, "\r\n")] = 0;
        if (strncmp(line, "view=", 5) == 0) {
            int v = atoi(line + 5);
            if (v >= 0 && v < VIEW_COUNT) {
                m->view = (view_mode_t)v;
            }
        } else if (strncmp(line, "sort=", 5) == 0) {
            int v = atoi(line + 5);
            if (v >= 0 && v < SORT_COUNT) {
                m->sort = (sort_mode_t)v;
            }
        } else if (strncmp(line, "timeout=", 8) == 0) {
            m->timeout_s = (uint32_t)strtoul(line + 8, NULL, 10);
            m->module->game_timeout_ms = m->timeout_s * 1000;
        } else if (strncmp(line, "last=", 5) == 0) {
            m->last_title_id = (uint32_t)strtoul(line + 5, NULL, 16);
        } else if (strncmp(line, "fav=", 4) == 0 && m->favorite_count < MAX_FAVORITES) {
            uint32_t id = (uint32_t)strtoul(line + 4, NULL, 16);
            if (id && !is_favorite(m, id)) {
                m->favorites[m->favorite_count++] = id;
            }
        } else if (strncmp(line, "recent=", 7) == 0 && m->recent_count < MAX_RECENTS) {
            uint32_t id = (uint32_t)strtoul(line + 7, NULL, 16);
            if (id && recent_rank(m, id) < 0) {
                m->recents[m->recent_count++] = id;
            }
        } else if (strncmp(line, "cheat=", 6) == 0) {
            char *eq = strchr(line + 6, '=');
            if (eq) {
                *eq = 0;
                uint32_t id = (uint32_t)strtoul(line + 6, NULL, 16);
                uint32_t mask = (uint32_t)strtoul(eq + 1, NULL, 16);
                set_cheat_mask(m, id, mask);
            }
        } else if (strncmp(line, "vnic_off=", 9) == 0 && m->vnic_off_count < MAX_FAVORITES) {
            uint32_t id = (uint32_t)strtoul(line + 9, NULL, 16);
            if (id && !is_vnic_disabled(m, id)) {
                m->vnic_off[m->vnic_off_count++] = id;
            }
        }
    }
    fclose(f);
}

static void save_state(const menu_t *m)
{
    FILE *f = fopen(STATE_PATH, "w");
    if (!f) {
        return;
    }
    fprintf(f, "view=%d\n", (int)m->view);
    fprintf(f, "sort=%d\n", (int)m->sort);
    fprintf(f, "timeout=%lu\n", (unsigned long)m->timeout_s);
    if (m->last_title_id) {
        fprintf(f, "last=%08lx\n", (unsigned long)m->last_title_id);
    }
    for (int i = 0; i < m->favorite_count; i++) {
        fprintf(f, "fav=%08lx\n", (unsigned long)m->favorites[i]);
    }
    for (int i = 0; i < m->recent_count; i++) {
        fprintf(f, "recent=%08lx\n", (unsigned long)m->recents[i]);
    }
    for (int i = 0; i < m->cheat_mask_count; i++) {
        if (m->cheat_masks[i].mask) {
            fprintf(f, "cheat=%08lx=%08lx\n", (unsigned long)m->cheat_masks[i].title_id,
                    (unsigned long)m->cheat_masks[i].mask);
        }
    }
    for (int i = 0; i < m->vnic_off_count; i++) {
        fprintf(f, "vnic_off=%08lx\n", (unsigned long)m->vnic_off[i]);
    }
    fclose(f);
}

static bool matches_region(const game_record_t *g, region_filter_t rf)
{
    switch (rf) {
    case REG_ALL:
        return true;
    case REG_NTSCU:
        return (g->xbe_regions & 1u) != 0 || strstr(g->region, "NTSC-U") != NULL || strstr(g->region, "USA") != NULL;
    case REG_NTSCJ:
        return (g->xbe_regions & 2u) != 0 || strstr(g->region, "NTSC-J") != NULL || strstr(g->region, "Japan") != NULL;
    case REG_PAL:
        return (g->xbe_regions & 4u) != 0 || strstr(g->region, "PAL") != NULL || strstr(g->region, "Europe") != NULL;
    default:
        return true;
    }
}

static menu_t *g_sort_ctx;

static int compare_games(const void *pa, const void *pb)
{
    const menu_t *m = g_sort_ctx;
    int ia = *(const int *)pa;
    int ib = *(const int *)pb;
    const game_record_t *a = &m->games[ia];
    const game_record_t *b = &m->games[ib];

    if (m->filter == FILTER_RECENT) {
        int ra = recent_rank(m, a->title_id);
        int rb = recent_rank(m, b->title_id);
        if (ra != rb) {
            return ra - rb;
        }
    }

    int cmp = 0;
    switch (m->sort) {
    case SORT_TITLE:
        cmp = ascii_icmp(sort_title_key(a->title), sort_title_key(b->title));
        break;
    case SORT_DATE:
        if (!a->release_date[0] && b->release_date[0]) {
            cmp = 1;
        } else if (a->release_date[0] && !b->release_date[0]) {
            cmp = -1;
        } else {
            cmp = strcmp(a->release_date, b->release_date);
        }
        break;
    case SORT_REGION:
        cmp = ascii_icmp(a->region, b->region);
        break;
    case SORT_GENRE:
        if (!a->genre[0] && b->genre[0]) {
            cmp = 1;
        } else if (a->genre[0] && !b->genre[0]) {
            cmp = -1;
        } else {
            cmp = ascii_icmp(a->genre, b->genre);
        }
        break;
    case SORT_SIZE:
        cmp = a->size > b->size ? -1 : (a->size < b->size ? 1 : 0);
        break;
    default:
        break;
    }
    if (cmp == 0) {
        cmp = ascii_icmp(a->title, b->title);
    }
    return cmp;
}

static void clamp_scroll(menu_t *m)
{
    if (m->visible_count <= 0) {
        m->selected = 0;
        m->top = 0;
        return;
    }
    if (m->selected < 0) {
        m->selected = 0;
    }
    if (m->selected >= m->visible_count) {
        m->selected = m->visible_count - 1;
    }
    if (m->view == VIEW_LIST) {
        if (m->selected < m->top) {
            m->top = m->selected;
        }
        if (m->selected >= m->top + LIST_ROWS) {
            m->top = m->selected - LIST_ROWS + 1;
        }
        int max_top = m->visible_count > LIST_ROWS ? m->visible_count - LIST_ROWS : 0;
        if (m->top > max_top) {
            m->top = max_top;
        }
    } else if (m->view == VIEW_COMPACT) {
        if (m->selected < m->top) {
            m->top = m->selected;
        }
        if (m->selected >= m->top + COMPACT_ROWS) {
            m->top = m->selected - COMPACT_ROWS + 1;
        }
        int max_top = m->visible_count > COMPACT_ROWS ? m->visible_count - COMPACT_ROWS : 0;
        if (m->top > max_top) {
            m->top = max_top;
        }
    } else if (m->view == VIEW_GRID) {
        int sel_row = m->selected / GRID_COLS;
        int top_row = m->top / GRID_COLS;
        if (sel_row < top_row) {
            top_row = sel_row;
        }
        if (sel_row >= top_row + GRID_ROWS) {
            top_row = sel_row - GRID_ROWS + 1;
        }
        int total_rows = (m->visible_count + GRID_COLS - 1) / GRID_COLS;
        int max_row = total_rows > GRID_ROWS ? total_rows - GRID_ROWS : 0;
        if (top_row > max_row) {
            top_row = max_row;
        }
        if (top_row < 0) {
            top_row = 0;
        }
        m->top = top_row * GRID_COLS;
    } else {
        m->top = 0;
    }
    if (m->top < 0) {
        m->top = 0;
    }
}

static void rebuild_visible(menu_t *m, uint32_t keep_title_id)
{
    m->visible_count = 0;
    if (!m->visible || !m->count) {
        m->selected = 0;
        m->top = 0;
        return;
    }
    for (uint32_t i = 0; i < m->count; i++) {
        const game_record_t *g = &m->games[i];
        if (m->filter == FILTER_FAVORITES && !is_favorite(m, g->title_id)) {
            continue;
        }
        if (m->filter == FILTER_RECENT && recent_rank(m, g->title_id) < 0) {
            continue;
        }
        if (m->filter == FILTER_CHEATS && !(g->xbe_regions & GAME_FLAG_HAS_CHEATS) &&
            get_cheat_mask(m, g->title_id) == 0) {
            continue;
        }
        if (!matches_region(g, m->region_filter)) {
            continue;
        }
        if (m->genre_filter > 0 && m->genre_filter <= m->genre_count) {
            if (!ascii_stristr(g->genre, m->genres[m->genre_filter - 1])) {
                continue;
            }
        }
        if (m->letter_filter > 0) {
            char expected = m->letter_filter == 1 ? '#' : (char)('A' + (m->letter_filter - 2));
            if (title_letter(g->title) != expected) {
                continue;
            }
        }
        if (m->search[0]) {
            if (!ascii_stristr(g->title, m->search) && !ascii_stristr(g->developer, m->search) &&
                !ascii_stristr(g->genre, m->search) && !ascii_stristr(g->file, m->search)) {
                continue;
            }
        }
        m->visible[m->visible_count++] = (int)i;
    }
    if (m->visible_count > 1) {
        g_sort_ctx = m;
        qsort(m->visible, (size_t)m->visible_count, sizeof(int), compare_games);
    }
    m->selected = 0;
    if (keep_title_id) {
        for (int i = 0; i < m->visible_count; i++) {
            if (m->games[m->visible[i]].title_id == keep_title_id) {
                m->selected = i;
                break;
            }
        }
    }
    m->top = 0;
    clamp_scroll(m);
}

static game_record_t *selected_game(menu_t *m)
{
    if (!m->visible_count || m->selected < 0 || m->selected >= m->visible_count) {
        return NULL;
    }
    return &m->games[m->visible[m->selected]];
}

static void free_game_cheats(menu_t *m)
{
    free(m->cheat_buf);
    m->cheat_buf = NULL;
    m->cheat_records = NULL;
    m->cheat_record_count = 0;
    m->cheat_ops = NULL;
    m->cheat_op_count = 0;
    m->cheat_vol = 0;
    m->cheat_loaded = false;
    m->cheat_failed = false;
    m->cheat_sel = 0;
    m->cheat_top = 0;
}

static bool load_game_cheats(menu_t *m, uint32_t game_vol)
{
    if (m->cheat_loaded && m->cheat_vol == game_vol) {
        return true;
    }
    free_game_cheats(m);
    uint64_t sz = 0;
    int32_t st = m->module->info(NETDISK_CHEATS_VOLUME | game_vol, &sz);
    if (!NT_SUCCESS(st) || sz < sizeof(cheat_header_t) || sz > 256u * 1024u) {
        snprintf(m->status, sizeof m->status, "Unable to fetch cheats (%08lx)", (unsigned long)st);
        m->cheat_failed = true;
        return false;
    }
    uint8_t *buf = malloc((size_t)sz);
    if (!buf) {
        snprintf(m->status, sizeof m->status, "Out of memory loading cheats");
        m->cheat_failed = true;
        return false;
    }
    st = m->module->fetch(NETDISK_CHEATS_VOLUME | game_vol, 0, buf, (uint32_t)sz);
    cheat_header_t *h = (cheat_header_t *)buf;
    uint64_t expected = NT_SUCCESS(st) ? sizeof *h + (uint64_t)h->count * sizeof(cheat_record_t) +
                                             (uint64_t)h->op_count * sizeof(netdisk_cheat_op_t)
                                       : 0;
    if (!NT_SUCCESS(st) || h->magic != CHEATS_MAGIC || h->record_size != sizeof(cheat_record_t) || expected != sz) {
        free(buf);
        snprintf(m->status, sizeof m->status, "Invalid cheats catalog (%08lx)", (unsigned long)st);
        m->cheat_failed = true;
        return false;
    }
    m->cheat_buf = buf;
    m->cheat_vol = game_vol;
    m->cheat_loaded = true;
    m->cheat_record_count = h->count;
    m->cheat_records = (cheat_record_t *)(buf + sizeof *h);
    m->cheat_op_count = h->op_count;
    m->cheat_ops = (netdisk_cheat_op_t *)(buf + sizeof *h + (size_t)h->count * sizeof(cheat_record_t));
    for (uint32_t i = 0; i < m->cheat_record_count; i++) {
        m->cheat_records[i].name[sizeof m->cheat_records[i].name - 1] = 0;
        m->cheat_records[i].description[sizeof m->cheat_records[i].description - 1] = 0;
    }
    return true;
}

static uint32_t enabled_mem_op_count(const menu_t *m, uint32_t mask)
{
    uint32_t total = 0;
    uint32_t limit = m->cheat_record_count < 32 ? m->cheat_record_count : 32;
    for (uint32_t i = 0; i < limit; i++) {
        if ((mask & (1u << i)) && (m->cheat_records[i].flags & CHEAT_FLAG_MEM)) {
            total += m->cheat_records[i].mem_op_count;
        }
    }
    return total;
}

static void stage_memory_cheats(menu_t *m, const game_record_t *g, uint32_t mask)
{
    m->module->cheat_count = 0;
    if (!g || mask == 0) {
        return;
    }
    if (!load_game_cheats(m, g->volume)) {
        return;
    }
    uint32_t out = 0;
    uint32_t limit = m->cheat_record_count < 32 ? m->cheat_record_count : 32;
    for (uint32_t i = 0; i < limit; i++) {
        if (!(mask & (1u << i))) {
            continue;
        }
        const cheat_record_t *r = &m->cheat_records[i];
        if (!(r->flags & CHEAT_FLAG_MEM) || !r->mem_op_count) {
            continue;
        }
        if (r->mem_op_count > NETDISK_MAX_CHEAT_OPS - out) {
            snprintf(m->status, sizeof m->status, "Skipped %s (exceeds %u memory ops)",
                     r->name, (unsigned)NETDISK_MAX_CHEAT_OPS);
            continue;
        }
        for (uint32_t k = 0; k < r->mem_op_count; k++) {
            uint32_t idx = (uint32_t)r->mem_op_offset + k;
            if (idx >= m->cheat_op_count) {
                break;
            }
            m->module->cheats[out++] = m->cheat_ops[idx];
        }
    }
    m->module->cheat_count = out;
}

static void free_catalog(menu_t *m)
{
    free_game_cheats(m);
    if (m->covers) {
        for (uint32_t i = 0; i < m->count; i++) {
            if (m->covers[i]) {
                SDL_FreeSurface(m->covers[i]);
            }
        }
        free(m->covers);
        m->covers = NULL;
    }
    free(m->cover_lru);
    m->cover_lru = NULL;
    free(m->cover_failed);
    m->cover_failed = NULL;
    free(m->visible);
    m->visible = NULL;
    free(m->catalog_buf);
    m->catalog_buf = NULL;
    m->games = NULL;
    m->count = 0;
    m->visible_count = 0;
    m->cached_covers = 0;
}

static void evict_cover_if_needed(menu_t *m)
{
    if (m->cached_covers < MAX_CACHED_COVERS) {
        return;
    }
    int oldest = -1;
    uint32_t oldest_tick = UINT32_MAX;
    for (uint32_t i = 0; i < m->count; i++) {
        if (m->covers[i] && m->cover_lru[i] < oldest_tick) {
            oldest_tick = m->cover_lru[i];
            oldest = (int)i;
        }
    }
    if (oldest >= 0) {
        SDL_FreeSurface(m->covers[oldest]);
        m->covers[oldest] = NULL;
        m->cover_lru[oldest] = 0;
        m->cached_covers--;
    }
}

static SDL_Surface *cover_cached(menu_t *m, int game_idx)
{
    if (game_idx < 0 || (uint32_t)game_idx >= m->count) {
        return NULL;
    }
    if (m->covers[game_idx]) {
        m->cover_lru[game_idx] = ++m->lru_clock;
    }
    return m->covers[game_idx];
}

static bool fetch_cover_now(menu_t *m, int game_idx)
{
    if (game_idx < 0 || (uint32_t)game_idx >= m->count) {
        return false;
    }
    if (m->covers[game_idx] || m->cover_failed[game_idx] || !m->games[game_idx].cover_bytes) {
        return false;
    }
    uint32_t bytes = (uint32_t)m->cover_w * m->cover_h * 4;
    if (m->games[game_idx].cover_bytes != bytes) {
        m->cover_failed[game_idx] = 1;
        return false;
    }
    evict_cover_if_needed(m);
    SDL_Surface *s = SDL_CreateRGBSurfaceWithFormat(0, m->cover_w, m->cover_h, 32, SDL_PIXELFORMAT_ARGB8888);
    if (!s) {
        return false;
    }
    uint32_t want_tag = m->games[game_idx].xbe_regions & GAME_FLAG_COVER_TAG_MASK;
    char cpath[96];
    cover_cache_path(&m->games[game_idx], cpath, sizeof cpath);
    bool from_disk = false;
    FILE *cf = fopen(cpath, "rb");
    if (cf) {
        SDL_LockSurface(s);
        size_t got = fread(s->pixels, 1, bytes, cf);
        SDL_UnlockSurface(s);
        uint32_t disk_tag = 0;
        size_t tag_got = fread(&disk_tag, 1, sizeof disk_tag, cf);
        fclose(cf);
        if (got == bytes && (want_tag == 0 || (tag_got == sizeof disk_tag && disk_tag == want_tag))) {
            from_disk = true;
        }
    }
    if (!from_disk) {
        SDL_LockSurface(s);
        uint32_t timeout_ms = m->module->timeout_ms;
        m->module->timeout_ms = COVER_TIMEOUT_MS;
        int32_t status = m->module->fetch(NETDISK_COVER_VOLUME | m->games[game_idx].volume, 0, s->pixels, bytes);
        m->module->timeout_ms = timeout_ms;
        SDL_UnlockSurface(s);
        if (!NT_SUCCESS(status)) {
            SDL_FreeSurface(s);
            m->cover_failed[game_idx] = 1;
            snprintf(m->status, sizeof m->status, "Cover fetch failed (%08lx)", (unsigned long)status);
            m->cover_pending = false;
            return true;
        }
        if (!m->cover_cache_ready) {
            CreateDirectoryA(COVER_CACHE_DIR, NULL);
            m->cover_cache_ready = true;
        }
        FILE *wf = fopen(cpath, "wb");
        if (wf) {
            SDL_LockSurface(s);
            fwrite(s->pixels, 1, bytes, wf);
            SDL_UnlockSurface(s);
            if (want_tag != 0) {
                fwrite(&want_tag, 1, sizeof want_tag, wf);
            }
            fclose(wf);
        }
    }
    uint32_t alpha = UINT32_MAX;
    for (uint32_t i = 0; i < bytes / 4; i++) {
        alpha &= ((const uint32_t *)s->pixels)[i];
    }
    if (alpha >> 24 == 0xFF) {
        SDL_SetSurfaceBlendMode(s, SDL_BLENDMODE_NONE);
    }
    m->covers[game_idx] = s;
    m->cover_lru[game_idx] = ++m->lru_clock;
    m->cached_covers++;
    return true;
}

static bool fetch_one_visible_cover(menu_t *m)
{
    if (!m->visible_count) {
        return false;
    }
    if (m->view == VIEW_COMPACT && m->overlay != OVERLAY_INFO) {
        return false;
    }
    int sel_game = m->visible[m->selected];
    if (fetch_cover_now(m, sel_game)) {
        return true;
    }
    if (m->view == VIEW_GRID) {
        int end = m->top + GRID_PAGE;
        if (end > m->visible_count) {
            end = m->visible_count;
        }
        for (int i = m->top; i < end; i++) {
            if (fetch_cover_now(m, m->visible[i])) {
                return true;
            }
        }
    } else if (m->view == VIEW_CAROUSEL && m->visible_count > 1) {
        int left = (m->selected - 1 + m->visible_count) % m->visible_count;
        int right = (m->selected + 1) % m->visible_count;
        if (fetch_cover_now(m, m->visible[right])) {
            return true;
        }
        if (fetch_cover_now(m, m->visible[left])) {
            return true;
        }
    }
    return false;
}

static bool has_missing_visible_cover(menu_t *m)
{
    if (!m->visible_count || (m->view == VIEW_COMPACT && m->overlay != OVERLAY_INFO)) {
        return false;
    }
    int check[10];
    int n = 0;
    check[n++] = m->visible[m->selected];
    if (m->view == VIEW_GRID) {
        int end = m->top + GRID_PAGE;
        if (end > m->visible_count) {
            end = m->visible_count;
        }
        for (int i = m->top; i < end && n < 10; i++) {
            check[n++] = m->visible[i];
        }
    } else if (m->view == VIEW_CAROUSEL && m->visible_count > 1) {
        check[n++] = m->visible[(m->selected + 1) % m->visible_count];
        check[n++] = m->visible[(m->selected - 1 + m->visible_count) % m->visible_count];
    }
    for (int i = 0; i < n; i++) {
        int g = check[i];
        if (!m->covers[g] && !m->cover_failed[g] && m->games[g].cover_bytes) {
            return true;
        }
    }
    return false;
}

static void draw_cover_box(menu_t *m, int game_idx, int x, int y, int w, int h, bool dim_placeholder)
{
    SDL_Rect rect = {x, y, w, h};
    SDL_Surface *cover = cover_cached(m, game_idx);
    if (cover) {
        SDL_BlitScaled(cover, NULL, m->screen, &rect);
        return;
    }
    const game_record_t *g = &m->games[game_idx];
    fill_rect(m->screen, x, y, w, h, dim_placeholder ? ROW_ALT : CARD_BG);
    draw_border(m->screen, x, y, w, h, 1, BORDER_DIM);
    char init[4];
    title_initials(g->title, init);
    TTF_Font *f = w >= 120 ? m->large : m->bold;
    int ih = TTF_FontHeight(f);
    draw_text_centered(m, f, init, x + 4, y + (h - ih) / 2 - 12, w - 8, dim_placeholder ? MUTED : DIM);
    const char *sub = g->cover_bytes && !m->cover_failed[game_idx] ? "Loading..." : g->serial;
    draw_text_centered(m, m->small, sub, x + 4, y + h - 24, w - 8, MUTED);
}

static void draw_scrollbar(menu_t *m, int x, int y, int h, int top, int page, int total)
{
    if (total <= page || page <= 0) {
        return;
    }
    fill_rect(m->screen, x, y, 4, h, BAR_BG);
    int thumb_h = h * page / total;
    if (thumb_h < 18) {
        thumb_h = 18;
    }
    int max_top = total - page;
    int thumb_y = y + (max_top > 0 ? (h - thumb_h) * top / max_top : 0);
    fill_rect(m->screen, x, thumb_y, 4, thumb_h, ACCENT);
}

static void draw_header(menu_t *m)
{
    fill_rect(m->screen, 0, 0, SCREEN_W, HEADER_H, BAR_BG);
    draw_text(m, m->bold, "XND", MARGIN_X, 15, ACCENT, 80);

    int px = MARGIN_X + 66;
    char pill[64];
    snprintf(pill, sizeof pill, "%s", FILTER_NAMES[m->filter]);
    int pw = text_width(m->small, pill) + 16;
    fill_rect(m->screen, px, 16, pw, 22, m->filter == FILTER_ALL ? CARD_BG : SEL_BG);
    draw_border(m->screen, px, 16, pw, 22, 1, m->filter == FILTER_ALL ? BORDER_DIM : ACCENT);
    draw_text(m, m->small, pill, px + 8, 19, WHITE, pw - 8);
    px += pw + 8;

    if (m->region_filter != REG_ALL) {
        snprintf(pill, sizeof pill, "%s", REGION_NAMES[m->region_filter]);
        pw = text_width(m->small, pill) + 14;
        fill_rect(m->screen, px, 16, pw, 22, CARD_BG);
        draw_border(m->screen, px, 16, pw, 22, 1, ACCENT);
        draw_text(m, m->small, pill, px + 7, 19, ACCENT, pw - 8);
        px += pw + 8;
    }
    if (m->genre_filter > 0 && m->genre_filter <= m->genre_count) {
        snprintf(pill, sizeof pill, "%.14s", m->genres[m->genre_filter - 1]);
        pw = text_width(m->small, pill) + 14;
        fill_rect(m->screen, px, 16, pw, 22, CARD_BG);
        draw_border(m->screen, px, 16, pw, 22, 1, ACCENT);
        draw_text(m, m->small, pill, px + 7, 19, ACCENT, pw - 8);
        px += pw + 8;
    }
    if (m->letter_filter > 0) {
        snprintf(pill, sizeof pill, "%c", m->letter_filter == 1 ? '#' : (char)('A' + m->letter_filter - 2));
        pw = text_width(m->small, pill) + 14;
        fill_rect(m->screen, px, 16, pw, 22, CARD_BG);
        draw_border(m->screen, px, 16, pw, 22, 1, ACCENT);
        draw_text(m, m->small, pill, px + 7, 19, ACCENT, pw - 8);
        px += pw + 8;
    }
    if (m->search[0]) {
        snprintf(pill, sizeof pill, "\"%.14s\"", m->search);
        pw = text_width(m->small, pill) + 14;
        fill_rect(m->screen, px, 16, pw, 22, SEL_BG);
        draw_border(m->screen, px, 16, pw, 22, 1, GOLD);
        draw_text(m, m->small, pill, px + 7, 19, GOLD, pw - 8);
        px += pw + 8;
    }

    char right[96];
    if (!m->catalog_ok) {
        snprintf(right, sizeof right, "Offline  •  %s", m->server);
    } else if (m->visible_count == (int)m->count) {
        snprintf(right, sizeof right, "%d games  •  %s", m->visible_count, VIEW_NAMES[m->view]);
    } else {
        snprintf(right, sizeof right, "%d / %lu  •  %s", m->visible_count, (unsigned long)m->count,
                 VIEW_NAMES[m->view]);
    }
    int rw = text_width(m->small, right);
    int rx = SCREEN_W - MARGIN_X - rw;
    if (rx < px + 6) {
        rx = px + 6;
    }
    draw_text(m, m->small, right, rx, 19, DIM, SCREEN_W - MARGIN_X - rx);
}

static void draw_footer(menu_t *m)
{
    fill_rect(m->screen, 0, SCREEN_H - FOOTER_H, SCREEN_W, FOOTER_H, BAR_BG);
    const char *text = m->status[0] ? m->status : NULL;
    if (!text) {
        if (!m->catalog_ok) {
            text = "A  Retry connection        Back  Dashboard";
        } else if (m->overlay == OVERLAY_INFO) {
            text = "Up/Down Scroll    A Play    Y Cheats    X Fav    B/Wht Close";
        } else if (m->overlay == OVERLAY_OPTIONS) {
            text = "Up/Down Select    Left/Right/A Change    B/Start Close";
        } else if (m->overlay == OVERLAY_CHEATS) {
            text = "Up/Down Select    A Toggle    X Clear All    B/Back Close";
        } else if (m->overlay == OVERLAY_SEARCH) {
            text = "D-Pad Move    A Type    X Backspace    Y Clear    B/Back Close";
        } else {
            text = "A Play   Y View   X Fav   Wht Info   Blk Filter   LT/RT Jump   Start Menu";
        }
    }
    draw_text(m, m->small, text, MARGIN_X, SCREEN_H - 29, m->status[0] ? ACCENT : DIM, SCREEN_W - 2 * MARGIN_X);
}

static void render_empty(menu_t *m)
{
    if (!m->catalog_ok) {
        draw_text_centered(m, m->bold, "Unable to reach XND server", MARGIN_X, 175, SCREEN_W - 2 * MARGIN_X, WHITE);
        char msg[160];
        snprintf(msg, sizeof msg, "Server: %s", m->server);
        draw_text_centered(m, m->font, msg, MARGIN_X, 210, SCREEN_W - 2 * MARGIN_X, DIM);
        draw_text_centered(m, m->small, "Press A to retry, or Back to return to the dashboard.", MARGIN_X, 248,
                           SCREEN_W - 2 * MARGIN_X, ACCENT);
        return;
    }
    const char *msg = m->count == 0 ? "No games found on the server." : "No games match the current filter.";
    draw_text_centered(m, m->font, msg, MARGIN_X, 200, SCREEN_W - 2 * MARGIN_X, DIM);
    if (m->count > 0) {
        draw_text_centered(m, m->small, "Press Black to change filter, or Start to reset filters.", MARGIN_X, 234,
                           SCREEN_W - 2 * MARGIN_X, ACCENT);
    }
}

static void render_list_view(menu_t *m)
{
    for (int row = 0; row < LIST_ROWS && m->top + row < m->visible_count; row++) {
        int vi = m->top + row;
        int gi = m->visible[vi];
        const game_record_t *g = &m->games[gi];
        int y = LIST_Y + row * ROW_H;
        bool sel = (vi == m->selected);
        if (sel) {
            fill_rect(m->screen, LIST_X - 6, y - 2, LIST_W + 10, ROW_H, SEL_BG);
            fill_rect(m->screen, LIST_X - 6, y - 2, 3, ROW_H, ACCENT);
        }
        bool fav = is_favorite(m, g->title_id);
        int tx = LIST_X;
        int tw = LIST_W;
        if (fav) {
            draw_text(m, m->font, "*", tx, y, GOLD, 14);
            tx += 14;
            tw -= 14;
        }
        draw_text(m, m->font, g->title, tx, y, sel ? WHITE : DIM, tw);
    }
    draw_scrollbar(m, LIST_X + LIST_W + 8, LIST_Y, LIST_ROWS * ROW_H, m->top, LIST_ROWS, m->visible_count);

    char pos[48];
    snprintf(pos, sizeof pos, "%d / %d  •  %s", m->selected + 1, m->visible_count, SORT_NAMES[m->sort]);
    draw_text(m, m->small, pos, LIST_X, LIST_Y + LIST_ROWS * ROW_H + 3, MUTED, LIST_W + 16);

    game_record_t *g = selected_game(m);
    if (!g) {
        return;
    }
    int gi = m->visible[m->selected];
    draw_cover_box(m, gi, PANEL_X, LIST_Y, COVER_SHOWN_W, COVER_SHOWN_H, false);
    if (is_favorite(m, g->title_id)) {
        fill_rect(m->screen, PANEL_X + COVER_SHOWN_W - 22, LIST_Y + 4, 18, 18, DARK);
        draw_text(m, m->bold, "*", PANEL_X + COVER_SHOWN_W - 18, LIST_Y + 3, GOLD, 14);
    }

    int x = PANEL_X + COVER_SHOWN_W + 12;
    int w = SCREEN_W - MARGIN_X - x;
    int y = draw_wrapped(m, m->bold, g->title, x, LIST_Y, w, LIST_Y + 72, WHITE);
    char line[160];
    y += 4;
    if (g->release_date[0]) {
        y += draw_text(m, m->small, g->release_date, x, y, DIM, w);
    }
    if (g->region[0]) {
        y += draw_text(m, m->small, g->region, x, y, DIM, w);
    }
    if (g->genre[0]) {
        y = draw_wrapped(m, m->small, g->genre, x, y, w, y + 36, ACCENT);
    }
    if (g->serial[0]) {
        y += draw_text(m, m->small, g->serial, x, y, DIM, w);
    }
    format_size(g->size, line, sizeof line);
    y += draw_text(m, m->small, line, x, y, DIM, w);
    int active_cheats = count_bits(get_cheat_mask(m, g->title_id));
    if (active_cheats > 0) {
        snprintf(line, sizeof line, "Cheats: %d active", active_cheats);
        draw_text(m, m->small, line, x, y + 2, GOLD, w);
    }

    int py = LIST_Y + COVER_SHOWN_H + 8;
    int pw = SCREEN_W - MARGIN_X - PANEL_X;
    if (g->developer[0] || g->publisher[0]) {
        snprintf(line, sizeof line, "%s%s%s", g->developer,
                 g->developer[0] && g->publisher[0] && strcmp(g->developer, g->publisher) ? " / " : "",
                 strcmp(g->developer, g->publisher) ? g->publisher : "");
        py = draw_wrapped(m, m->small, line, PANEL_X, py, pw, py + 36, WHITE);
    }
    draw_wrapped(m, m->small, g->summary[0] ? g->summary : g->file, PANEL_X, py + 2, pw, CONTENT_BOTTOM, DIM);
}

static void render_grid_view(menu_t *m)
{
    int start_x = (SCREEN_W - (GRID_COLS * GRID_CELL_W + (GRID_COLS - 1) * GRID_GAP_X)) / 2;
    int start_y = CONTENT_TOP + 2;

    for (int slot = 0; slot < GRID_PAGE && m->top + slot < m->visible_count; slot++) {
        int vi = m->top + slot;
        int gi = m->visible[vi];
        const game_record_t *g = &m->games[gi];
        int col = slot % GRID_COLS;
        int row = slot / GRID_COLS;
        int cx = start_x + col * (GRID_CELL_W + GRID_GAP_X);
        int cy = start_y + row * (GRID_CELL_H + GRID_GAP_Y);
        bool sel = (vi == m->selected);

        fill_rect(m->screen, cx, cy, GRID_CELL_W, GRID_CELL_H, sel ? SEL_BG : CARD_BG);
        draw_border(m->screen, cx, cy, GRID_CELL_W, GRID_CELL_H, sel ? 3 : 1, sel ? ACCENT : BORDER_DIM);

        int bx = cx + (GRID_CELL_W - GRID_COVER_W) / 2;
        int by = cy + (GRID_CELL_H - GRID_COVER_H) / 2;
        draw_cover_box(m, gi, bx, by, GRID_COVER_W, GRID_COVER_H, !sel);

        if (is_favorite(m, g->title_id)) {
            fill_rect(m->screen, cx + GRID_CELL_W - 22, cy + 5, 17, 17, DARK);
            draw_text(m, m->bold, "*", cx + GRID_CELL_W - 18, cy + 4, GOLD, 14);
        }
    }

    int total_rows = (m->visible_count + GRID_COLS - 1) / GRID_COLS;
    draw_scrollbar(m, SCREEN_W - 22, start_y, GRID_ROWS * GRID_CELL_H + GRID_GAP_Y, m->top / GRID_COLS, GRID_ROWS,
                   total_rows);

    int bar_y = start_y + GRID_ROWS * (GRID_CELL_H + GRID_GAP_Y) + 4;
    fill_rect(m->screen, MARGIN_X, bar_y, SCREEN_W - 2 * MARGIN_X, 46, CARD_BG);
    draw_border(m->screen, MARGIN_X, bar_y, SCREEN_W - 2 * MARGIN_X, 46, 1, BORDER_DIM);

    game_record_t *g = selected_game(m);
    if (g) {
        char sz[24], meta[180];
        format_size(g->size, sz, sizeof sz);
        draw_text(m, m->bold, g->title, MARGIN_X + 10, bar_y + 4, WHITE, SCREEN_W - 2 * MARGIN_X - 90);
        char pos[24];
        snprintf(pos, sizeof pos, "%d / %d", m->selected + 1, m->visible_count);
        int pw = text_width(m->small, pos);
        draw_text(m, m->small, pos, SCREEN_W - MARGIN_X - 10 - pw, bar_y + 7, ACCENT, pw + 4);
        snprintf(meta, sizeof meta, "%s%s%s%s%s  •  %s", g->release_date[0] ? g->release_date : "Unknown date",
                 g->region[0] ? "  •  " : "", g->region, g->genre[0] ? "  •  " : "", g->genre, sz);
        draw_text(m, m->small, meta, MARGIN_X + 10, bar_y + 26, DIM, SCREEN_W - 2 * MARGIN_X - 20);
    }
}

static void render_carousel_view(menu_t *m)
{
    int cw = 176, ch = 248;
    int cx = (SCREEN_W - cw) / 2;
    int cy = CONTENT_TOP + 8;

    int nw = 122, nh = 172;
    int ny = cy + (ch - nh) / 2;

    if (m->visible_count > 1) {
        int left_vi = (m->selected - 1 + m->visible_count) % m->visible_count;
        int right_vi = (m->selected + 1) % m->visible_count;
        int lx = cx - nw - 26;
        int rx = cx + cw + 26;
        draw_cover_box(m, m->visible[left_vi], lx, ny, nw, nh, true);
        draw_border(m->screen, lx - 1, ny - 1, nw + 2, nh + 2, 1, BORDER_DIM);
        if (m->visible_count > 2 || right_vi != left_vi) {
            draw_cover_box(m, m->visible[right_vi], rx, ny, nw, nh, true);
            draw_border(m->screen, rx - 1, ny - 1, nw + 2, nh + 2, 1, BORDER_DIM);
        }
        draw_text(m, m->bold, "<", lx - 24, ny + nh / 2 - 10, MUTED, 18);
        draw_text(m, m->bold, ">", rx + nw + 10, ny + nh / 2 - 10, MUTED, 18);
    }

    int gi = m->visible[m->selected];
    game_record_t *g = &m->games[gi];
    fill_rect(m->screen, cx - 4, cy - 4, cw + 8, ch + 8, SEL_BG);
    draw_border(m->screen, cx - 4, cy - 4, cw + 8, ch + 8, 3, ACCENT);
    draw_cover_box(m, gi, cx, cy, cw, ch, false);
    if (is_favorite(m, g->title_id)) {
        fill_rect(m->screen, cx + cw - 24, cy + 5, 19, 19, DARK);
        draw_text(m, m->bold, "*", cx + cw - 19, cy + 4, GOLD, 14);
    }

    int iy = cy + ch + 14;
    draw_text_centered(m, m->bold, g->title, MARGIN_X, iy, SCREEN_W - 2 * MARGIN_X, WHITE);
    char sz[24], meta[200];
    format_size(g->size, sz, sizeof sz);
    snprintf(meta, sizeof meta, "%d / %d  •  %s%s%s%s%s  •  %s", m->selected + 1, m->visible_count,
             g->release_date[0] ? g->release_date : "Unknown date", g->region[0] ? "  •  " : "", g->region,
             g->developer[0] ? "  •  " : "", g->developer, sz);
    draw_text_centered(m, m->small, meta, MARGIN_X, iy + 24, SCREEN_W - 2 * MARGIN_X, ACCENT);
    draw_wrapped(m, m->small, g->summary[0] ? g->summary : g->file, MARGIN_X + 20, iy + 44,
                 SCREEN_W - 2 * MARGIN_X - 40, CONTENT_BOTTOM, DIM);
}

static void render_compact_view(menu_t *m)
{
    int y0 = CONTENT_TOP + 2;
    fill_rect(m->screen, MARGIN_X, y0, SCREEN_W - 2 * MARGIN_X - 8, 22, BAR_BG);
    draw_text(m, m->small, "TITLE", MARGIN_X + 8, y0 + 3, ACCENT, 300);
    draw_text(m, m->small, "DATE", 358, y0 + 3, ACCENT, 76);
    draw_text(m, m->small, "REGION", 442, y0 + 3, ACCENT, 90);
    draw_text(m, m->small, "SIZE", 538, y0 + 3, ACCENT, 60);

    int list_top = y0 + 24;
    for (int row = 0; row < COMPACT_ROWS && m->top + row < m->visible_count; row++) {
        int vi = m->top + row;
        int gi = m->visible[vi];
        const game_record_t *g = &m->games[gi];
        int y = list_top + row * COMPACT_ROW_H;
        bool sel = (vi == m->selected);
        if (sel) {
            fill_rect(m->screen, MARGIN_X, y - 1, SCREEN_W - 2 * MARGIN_X - 8, COMPACT_ROW_H, SEL_BG);
            fill_rect(m->screen, MARGIN_X, y - 1, 3, COMPACT_ROW_H, ACCENT);
        } else if (row & 1) {
            fill_rect(m->screen, MARGIN_X, y - 1, SCREEN_W - 2 * MARGIN_X - 8, COMPACT_ROW_H, ROW_ALT);
        }
        int tx = MARGIN_X + 8;
        int tw = 310;
        if (is_favorite(m, g->title_id)) {
            draw_text(m, m->font, "*", tx, y, GOLD, 14);
            tx += 14;
            tw -= 14;
        }
        SDL_Color tc = sel ? WHITE : DIM;
        draw_text(m, m->font, g->title, tx, y, tc, tw);
        char year[12] = "";
        if (g->release_date[0]) {
            snprintf(year, sizeof year, "%.10s", g->release_date);
        }
        draw_text(m, m->small, year[0] ? year : "-", 358, y + 3, tc, 78);
        draw_text(m, m->small, g->region[0] ? g->region : "-", 442, y + 3, tc, 90);
        char sz[24];
        format_size(g->size, sz, sizeof sz);
        draw_text(m, m->small, sz, 538, y + 3, tc, 60);
    }
    draw_scrollbar(m, SCREEN_W - MARGIN_X - 4, list_top, COMPACT_ROWS * COMPACT_ROW_H, m->top, COMPACT_ROWS,
                   m->visible_count);
}

static void render_info_overlay(menu_t *m)
{
    game_record_t *g = selected_game(m);
    if (!g) {
        return;
    }
    int gi = m->visible[m->selected];
    int x = 44, y = 42, w = SCREEN_W - 88, h = SCREEN_H - 88;
    fill_rect(m->screen, x, y, w, h, DARK);
    draw_border(m->screen, x, y, w, h, 2, ACCENT);

    draw_cover_box(m, gi, x + 14, y + 14, 86, 122, false);
    int tx = x + 112;
    int tw = x + w - 14 - tx;
    int ty = draw_wrapped(m, m->bold, g->title, tx, y + 12, tw, y + 60, WHITE);
    char line[196];
    char sz[24];
    format_size(g->size, sz, sizeof sz);
    snprintf(line, sizeof line, "%s%s%s  •  %s  •  ID %08lX", g->release_date[0] ? g->release_date : "Unknown date",
             g->region[0] ? "  •  " : "", g->region, sz, (unsigned long)g->title_id);
    ty += draw_text(m, m->small, line, tx, ty + 3, ACCENT, tw) + 3;
    if (g->developer[0] || g->publisher[0]) {
        snprintf(line, sizeof line, "Dev/Pub: %s%s%s", g->developer,
                 g->developer[0] && g->publisher[0] && strcmp(g->developer, g->publisher) ? " / " : "",
                 strcmp(g->developer, g->publisher) ? g->publisher : "");
        ty += draw_text(m, m->small, line, tx, ty, WHITE, tw) + 2;
    }
    if (g->genre[0]) {
        snprintf(line, sizeof line, "Genre: %s", g->genre);
        ty += draw_text(m, m->small, line, tx, ty, DIM, tw) + 2;
    }
    int active_cheats = count_bits(get_cheat_mask(m, g->title_id));
    bool vnic_off = m->global_vnic_off || is_vnic_disabled(m, g->title_id);
    if (active_cheats > 0 || vnic_off) {
        snprintf(line, sizeof line, "Serial: %s  •  Cheats: %d (Y)  •  VNIC: %s",
                 g->serial[0] ? g->serial : "-", active_cheats, vnic_off ? "Shield" : "On");
        draw_text(m, m->small, line, tx, ty, GOLD, tw);
    } else {
        snprintf(line, sizeof line, "Serial: %s   File: %s", g->serial[0] ? g->serial : "-", g->file);
        draw_text(m, m->small, line, tx, ty, MUTED, tw);
    }

    int sy = y + 146;
    fill_rect(m->screen, x + 14, sy - 4, w - 28, 1, BORDER_DIM);
    int sh = y + h - 18 - sy;
    int line_h = TTF_FontLineSkip(m->small);
    int vis_lines = sh / line_h;
    char lines[MAX_SUMMARY_LINES][160];
    const char *body = g->summary[0] ? g->summary : "No summary available for this title.";
    int total_lines = wrap_lines(m->small, body, w - 38, lines, MAX_SUMMARY_LINES);
    m->info_max_scroll = total_lines > vis_lines ? total_lines - vis_lines : 0;
    if (m->info_scroll > m->info_max_scroll) {
        m->info_scroll = m->info_max_scroll;
    }
    if (m->info_scroll < 0) {
        m->info_scroll = 0;
    }
    for (int i = 0; i < vis_lines && m->info_scroll + i < total_lines; i++) {
        draw_text(m, m->small, lines[m->info_scroll + i], x + 16, sy + i * line_h, WHITE, w - 38);
    }
    draw_scrollbar(m, x + w - 16, sy, vis_lines * line_h, m->info_scroll, vis_lines, total_lines);
}

static void render_options_overlay(menu_t *m)
{
    int x = 86, y = 46, w = SCREEN_W - 172, h = 384;
    fill_rect(m->screen, x, y, w, h, DARK);
    draw_border(m->screen, x, y, w, h, 2, ACCENT);
    fill_rect(m->screen, x + 2, y + 2, w - 4, 38, BAR_BG);
    draw_text(m, m->bold, "XND Options", x + 16, y + 8, ACCENT, 160);
    if (m->module) {
        char net_info[80];
        uint32_t cip = m->module->client_ip;
        snprintf(net_info, sizeof net_info, "Xbox %u.%u.%u.%u -> %s",
                 cip & 0xFFu, (cip >> 8) & 0xFFu, (cip >> 16) & 0xFFu, (cip >> 24) & 0xFFu,
                 m->server[0] ? m->server : "auto");
        int nw = text_width(m->small, net_info);
        draw_text(m, m->small, net_info, x + w - 14 - (nw < 290 ? nw : 290), y + 12, DIM, 290);
    }

    const char *labels[OPT_COUNT] = {
        "Search Titles",       "Game Cheats / Patches", "Game Virtual NIC",  "View Mode",
        "Sort By",             "Filter List",           "Filter Region",     "Filter Genre",
        "Filter Letter",       "Read Timeout",          "Rediscover Server", "Reload Game List",
        "Reset All Filters",   "Unload XND & Exit",     "Return to Dashboard",
    };
    if (m->option_sel < m->option_top) {
        m->option_top = m->option_sel;
    }
    if (m->option_sel >= m->option_top + OPT_VISIBLE_ROWS) {
        m->option_top = m->option_sel - OPT_VISIBLE_ROWS + 1;
    }
    int max_top = OPT_COUNT > OPT_VISIBLE_ROWS ? OPT_COUNT - OPT_VISIBLE_ROWS : 0;
    if (m->option_top > max_top) {
        m->option_top = max_top;
    }
    if (m->option_top < 0) {
        m->option_top = 0;
    }

    char val[56];
    int list_y = y + 48;
    int row_h = 31;
    for (int row = 0; row < OPT_VISIBLE_ROWS && m->option_top + row < OPT_COUNT; row++) {
        int i = m->option_top + row;
        int ry = list_y + row * row_h;
        bool sel = (i == m->option_sel);
        if (sel) {
            fill_rect(m->screen, x + 10, ry - 2, w - 26, 26, SEL_BG);
            fill_rect(m->screen, x + 10, ry - 2, 3, 26, ACCENT);
        }
        draw_text(m, m->font, labels[i], x + 20, ry, sel ? WHITE : DIM, 220);
        val[0] = 0;
        switch (i) {
        case OPT_SEARCH:
            if (m->search[0]) {
                snprintf(val, sizeof val, "\"%.22s\" >", m->search);
            } else {
                snprintf(val, sizeof val, "Open >");
            }
            break;
        case OPT_CHEATS: {
            game_record_t *g = selected_game(m);
            if (!g) {
                snprintf(val, sizeof val, "None");
            } else {
                int active = count_bits(get_cheat_mask(m, g->title_id));
                if (active > 0) {
                    snprintf(val, sizeof val, "%d active >", active);
                } else {
                    snprintf(val, sizeof val, "Open >");
                }
            }
            break;
        }
        case OPT_VNIC: {
            game_record_t *g = selected_game(m);
            if (!g) {
                snprintf(val, sizeof val, "-");
            } else if (m->global_vnic_off) {
                snprintf(val, sizeof val, "Off (netlaunch.txt)");
            } else {
                snprintf(val, sizeof val, "< %s >", is_vnic_disabled(m, g->title_id) ? "Off (Shield)" : "On");
            }
            break;
        }
        case OPT_VIEW:
            snprintf(val, sizeof val, "< %s >", VIEW_NAMES[m->view]);
            break;
        case OPT_SORT:
            snprintf(val, sizeof val, "< %s >", SORT_NAMES[m->sort]);
            break;
        case OPT_FILTER:
            snprintf(val, sizeof val, "< %s >", FILTER_NAMES[m->filter]);
            break;
        case OPT_REGION:
            snprintf(val, sizeof val, "< %s >", REGION_NAMES[m->region_filter]);
            break;
        case OPT_GENRE:
            if (m->genre_filter <= 0 || m->genre_filter > m->genre_count) {
                snprintf(val, sizeof val, "< All >");
            } else {
                snprintf(val, sizeof val, "< %.22s >", m->genres[m->genre_filter - 1]);
            }
            break;
        case OPT_LETTER:
            if (m->letter_filter == 0) {
                snprintf(val, sizeof val, "< All >");
            } else if (m->letter_filter == 1) {
                snprintf(val, sizeof val, "< # >");
            } else {
                snprintf(val, sizeof val, "< %c >", (char)('A' + m->letter_filter - 2));
            }
            break;
        case OPT_TIMEOUT:
            if (m->timeout_s == 0) {
                snprintf(val, sizeof val, "< Forever >");
            } else {
                snprintf(val, sizeof val, "< %lu s >", (unsigned long)m->timeout_s);
            }
            break;
        default:
            break;
        }
        if (val[0]) {
            int vw = text_width(m->small, val);
            SDL_Color vc = ((i == OPT_CHEATS && strstr(val, "active")) ||
                            (i == OPT_SEARCH && m->search[0]) ||
                            (i == OPT_VNIC && strstr(val, "Off")))
                               ? GOLD
                               : (sel ? ACCENT : DIM);
            draw_text(m, m->small, val, x + w - 24 - vw, ry + 3, vc, vw + 4);
        }
    }
    draw_scrollbar(m, x + w - 12, list_y, OPT_VISIBLE_ROWS * row_h, m->option_top, OPT_VISIBLE_ROWS, OPT_COUNT);
}

static const char *KB_ROWS[4] = {
    "1234567890",
    "QWERTYUIOP",
    "ASDFGHJKL-",
    "ZXCVBNM _<",
};

static void render_search_overlay(menu_t *m)
{
    int x = 76, y = 78, w = SCREEN_W - 152, h = 304;
    fill_rect(m->screen, x, y, w, h, DARK);
    draw_border(m->screen, x, y, w, h, 2, ACCENT);
    fill_rect(m->screen, x + 2, y + 2, w - 4, 34, BAR_BG);
    draw_text(m, m->bold, "Search Library", x + 16, y + 8, ACCENT, 200);
    char cnt[48];
    snprintf(cnt, sizeof cnt, "%d matches", m->visible_count);
    int cw = text_width(m->small, cnt);
    draw_text(m, m->small, cnt, x + w - 16 - cw, y + 12, DIM, cw + 4);

    // Search input box
    int bx = x + 18, by = y + 48, bw = w - 36, bh = 34;
    fill_rect(m->screen, bx, by, bw, bh, CARD_BG);
    draw_border(m->screen, bx, by, bw, bh, 1, ACCENT);
    char shown[MAX_SEARCH + 4];
    snprintf(shown, sizeof shown, "%s_", m->search);
    draw_text(m, m->bold, shown, bx + 12, by + 6, WHITE, bw - 24);

    // 10x4 key grid
    int gx = x + 18, gy = y + 96;
    int kw = 42, kh = 38, gap = 3;
    for (int r = 0; r < 4; r++) {
        for (int c = 0; c < 10; c++) {
            int kx = gx + c * (kw + gap);
            int ky = gy + r * (kh + gap);
            bool sel = (r == m->kb_row && c == m->kb_col);
            fill_rect(m->screen, kx, ky, kw, kh, sel ? SEL_BG : CARD_BG);
            draw_border(m->screen, kx, ky, kw, kh, sel ? 2 : 1, sel ? ACCENT : BORDER_DIM);
            char ch = KB_ROWS[r][c];
            const char *lbl = NULL;
            char one[2] = {ch, 0};
            if (ch == ' ') {
                lbl = "SPC";
            } else if (ch == '_') {
                lbl = "CLR";
            } else if (ch == '<') {
                lbl = "DEL";
            } else {
                lbl = one;
            }
            draw_text_centered(m, strlen(lbl) > 1 ? m->small : m->bold, lbl, kx, ky + (strlen(lbl) > 1 ? 11 : 8),
                               kw, sel ? WHITE : DIM);
        }
    }
    draw_text_centered(m, m->small, "A: Type   X: Backspace   Y: Clear   Start/B: Done",
                       x + 12, y + h - 28, w - 24, DIM);
}

static void render_cheats_overlay(menu_t *m)
{
    game_record_t *g = selected_game(m);
    int x = 48, y = 44, w = SCREEN_W - 96, h = SCREEN_H - 92;
    fill_rect(m->screen, x, y, w, h, DARK);
    draw_border(m->screen, x, y, w, h, 2, ACCENT);
    fill_rect(m->screen, x + 2, y + 2, w - 4, 36, BAR_BG);
    draw_text(m, m->bold, "Cheats & Patches", x + 14, y + 9, ACCENT, 200);
    if (g) {
        char right[96];
        snprintf(right, sizeof right, "%.36s  [%08lX]", g->title, (unsigned long)g->title_id);
        int rw = text_width(m->small, right);
        int max_rw = w - 210;
        if (rw > max_rw) {
            rw = max_rw;
        }
        draw_text(m, m->small, right, x + w - 14 - rw, y + 12, DIM, max_rw);
    }

    if (!g) {
        draw_text_centered(m, m->font, "No game selected.", x + 16, y + 150, w - 32, DIM);
        return;
    }
    if (m->cheat_failed) {
        draw_text_centered(m, m->font, m->status[0] ? m->status : "Unable to fetch cheats from server.",
                           x + 16, y + 150, w - 32, WHITE);
        return;
    }
    if (!m->cheat_loaded || m->cheat_vol != g->volume) {
        draw_text_centered(m, m->font, "Loading cheats from server...", x + 16, y + 150, w - 32, ACCENT);
        return;
    }
    if (m->cheat_record_count == 0) {
        draw_text_centered(m, m->font, "No cheats or patches available for this game.", x + 16, y + 128, w - 32, WHITE);
        char hint[160];
        snprintf(hint, sizeof hint, "Add %08lX.json, .ips, or .bps files to the server /cheats folder",
                 (unsigned long)g->title_id);
        draw_text_centered(m, m->small, hint, x + 16, y + 166, w - 32, DIM);
        draw_text_centered(m, m->small, "Then use Start -> Reload Game List to rescan.", x + 16, y + 190, w - 32, MUTED);
        return;
    }

    uint32_t mask = get_cheat_mask(m, g->title_id);
    int list_y = y + 48;
    int row_h = 31;
    int list_h = CHEAT_ROWS * row_h;
    for (int row = 0; row < CHEAT_ROWS && m->cheat_top + row < (int)m->cheat_record_count; row++) {
        int idx = m->cheat_top + row;
        const cheat_record_t *r = &m->cheat_records[idx];
        int ry = list_y + row * row_h;
        bool sel = (idx == m->cheat_sel);
        bool on = idx < 32 && ((mask & (1u << idx)) != 0);
        if (sel) {
            fill_rect(m->screen, x + 10, ry - 2, w - 28, row_h - 2, SEL_BG);
            fill_rect(m->screen, x + 10, ry - 2, 3, row_h - 2, ACCENT);
        } else if (row & 1) {
            fill_rect(m->screen, x + 10, ry - 2, w - 28, row_h - 2, ROW_ALT);
        }

        draw_text(m, m->bold, on ? "[x]" : "[ ]", x + 18, ry, on ? ACCENT : MUTED, 32);

        const char *tag = "";
        SDL_Color tag_col = DIM;
        if ((r->flags & (CHEAT_FLAG_XBE | CHEAT_FLAG_MEM)) == (CHEAT_FLAG_XBE | CHEAT_FLAG_MEM)) {
            tag = "[XBE+MEM]";
            tag_col = GOLD;
        } else if (r->flags & CHEAT_FLAG_XBE) {
            tag = "[XBE]";
            tag_col = ACCENT;
        } else if (r->flags & CHEAT_FLAG_MEM) {
            tag = "[MEM]";
            tag_col = GOLD;
        }
        int tag_w = text_width(m->small, tag);
        if (tag[0]) {
            draw_text(m, m->small, tag, x + w - 24 - tag_w, ry + 3, tag_col, tag_w + 4);
        }
        int name_w = w - 82 - tag_w;
        draw_text(m, m->font, r->name, x + 52, ry + 1, sel ? WHITE : (on ? WHITE : DIM), name_w);
    }
    draw_scrollbar(m, x + w - 14, list_y, list_h, m->cheat_top, CHEAT_ROWS, (int)m->cheat_record_count);

    int desc_y = list_y + list_h + 6;
    fill_rect(m->screen, x + 12, desc_y, w - 24, 1, BORDER_DIM);
    char meta[96];
    snprintf(meta, sizeof meta, "%d enabled   •   %d / %lu   (changes apply on next launch)",
             count_bits(mask), m->cheat_sel + 1, (unsigned long)m->cheat_record_count);
    draw_text(m, m->small, meta, x + 16, desc_y + 6, ACCENT, w - 32);

    const cheat_record_t *cur = &m->cheat_records[m->cheat_sel];
    const char *desc = cur->description[0] ? cur->description : "No description provided.";
    draw_wrapped(m, m->small, desc, x + 16, desc_y + 26, w - 32, y + h - 8, DIM);
}

static void render_jump_badge(menu_t *m)
{
    if (!m->jump_badge[0] || SDL_TICKS_PASSED(SDL_GetTicks(), m->jump_badge_until)) {
        m->jump_badge[0] = 0;
        return;
    }
    int bw = text_width(m->large, m->jump_badge) + 28;
    if (bw < 56) {
        bw = 56;
    }
    int bx = SCREEN_W - MARGIN_X - bw - 6;
    int by = CONTENT_TOP + 8;
    fill_rect(m->screen, bx, by, bw, 46, BAR_BG);
    draw_border(m->screen, bx, by, bw, 46, 2, ACCENT);
    draw_text_centered(m, m->large, m->jump_badge, bx, by + 6, bw, ACCENT);
}

static void render(menu_t *m)
{
    fill_rect(m->screen, 0, 0, SCREEN_W, SCREEN_H, DARK);
    draw_header(m);
    if (!m->catalog_ok || m->visible_count == 0) {
        render_empty(m);
    } else {
        switch (m->view) {
        case VIEW_LIST:
            render_list_view(m);
            break;
        case VIEW_GRID:
            render_grid_view(m);
            break;
        case VIEW_CAROUSEL:
            render_carousel_view(m);
            break;
        case VIEW_COMPACT:
            render_compact_view(m);
            break;
        default:
            render_list_view(m);
            break;
        }
    }
    if (m->overlay == OVERLAY_INFO) {
        render_info_overlay(m);
    } else if (m->overlay == OVERLAY_OPTIONS) {
        render_options_overlay(m);
    } else if (m->overlay == OVERLAY_CHEATS) {
        render_cheats_overlay(m);
    } else if (m->overlay == OVERLAY_SEARCH) {
        render_search_overlay(m);
    } else {
        render_jump_badge(m);
    }
    draw_footer(m);
}

static void schedule_covers(menu_t *m, Uint32 delay_ms)
{
    m->cover_ready_at = SDL_GetTicks() + delay_ms;
    m->cover_pending = true;
}

static void move_selection(menu_t *m, int delta, bool wrap_single)
{
    if (!m->visible_count) {
        return;
    }
    int next = m->selected + delta;
    if (next < 0) {
        next = (wrap_single && delta == -1) ? m->visible_count - 1 : 0;
    } else if (next >= m->visible_count) {
        next = (wrap_single && delta == 1) ? 0 : m->visible_count - 1;
    }
    m->selected = next;
    clamp_scroll(m);
    m->status[0] = 0;
    schedule_covers(m, COVER_DEBOUNCE_MS);
}

static void group_key_for(const menu_t *m, const game_record_t *g, char out[24])
{
    switch (m->sort) {
    case SORT_TITLE:
        out[0] = title_letter(g->title);
        out[1] = 0;
        break;
    case SORT_DATE:
        snprintf(out, 24, "%.4s", g->release_date[0] ? g->release_date : "----");
        break;
    case SORT_REGION:
        snprintf(out, 24, "%.10s", g->region[0] ? g->region : "-");
        break;
    case SORT_GENRE:
        snprintf(out, 24, "%.10s", g->genre[0] ? g->genre : "-");
        break;
    case SORT_SIZE:
        format_size(g->size, out, 24);
        break;
    default:
        out[0] = 0;
        break;
    }
}

static void trigger_jump(menu_t *m, int dir)
{
    if (m->visible_count <= 1) {
        return;
    }
    if (m->sort == SORT_SIZE) {
        move_selection(m, dir * 10, false);
        game_record_t *g = selected_game(m);
        if (g) {
            group_key_for(m, g, m->jump_badge);
            m->jump_badge_until = SDL_GetTicks() + JUMP_BADGE_MS;
        }
        return;
    }
    char cur[24], cand[24];
    group_key_for(m, &m->games[m->visible[m->selected]], cur);
    int target = -1;
    if (dir > 0) {
        for (int i = m->selected + 1; i < m->visible_count; i++) {
            group_key_for(m, &m->games[m->visible[i]], cand);
            if (ascii_icmp(cand, cur) != 0) {
                target = i;
                break;
            }
        }
        if (target < 0) {
            target = 0;
        }
    } else {
        int i = m->selected - 1;
        while (i >= 0) {
            group_key_for(m, &m->games[m->visible[i]], cand);
            if (ascii_icmp(cand, cur) != 0) {
                break;
            }
            i--;
        }
        if (i < 0) {
            i = m->visible_count - 1;
        }
        group_key_for(m, &m->games[m->visible[i]], cur);
        while (i > 0) {
            group_key_for(m, &m->games[m->visible[i - 1]], cand);
            if (ascii_icmp(cand, cur) != 0) {
                break;
            }
            i--;
        }
        target = i;
    }
    m->selected = target;
    clamp_scroll(m);
    group_key_for(m, &m->games[m->visible[m->selected]], m->jump_badge);
    m->jump_badge_until = SDL_GetTicks() + JUMP_BADGE_MS;
    m->status[0] = 0;
    schedule_covers(m, COVER_DEBOUNCE_MS);
}

static bool load_catalog(menu_t *m, bool refresh_info, char *error, size_t error_size)
{
    netdisk_t *mod = m->module;
    uint8_t *data = NULL;
    catalog_header_t *h = NULL;
    for (int attempt = 0; attempt < 2; attempt++) {
        if (refresh_info || attempt > 0) {
            int32_t st = mod->select(NETDISK_CATALOG_VOLUME);
            if (!NT_SUCCESS(st)) {
                snprintf(error, error_size, "server unreachable (%08lx)", (unsigned long)st);
                m->catalog_ok = false;
                return false;
            }
        }
        if (mod->disk_size < sizeof(catalog_header_t) || mod->disk_size > 16u * 1024 * 1024) {
            snprintf(error, error_size, "catalog size %lu is not plausible", (unsigned long)mod->disk_size);
            m->catalog_ok = false;
            return false;
        }
        uint32_t size = (uint32_t)mod->disk_size;
        data = malloc(size);
        if (!data) {
            snprintf(error, error_size, "out of memory for the catalog");
            m->catalog_ok = false;
            return false;
        }
        int32_t status = mod->fetch(NETDISK_CATALOG_VOLUME, 0, data, size);
        h = (catalog_header_t *)data;
        if (NT_SUCCESS(status) && h->magic == CATALOG_MAGIC && h->record_size == sizeof(game_record_t) &&
            sizeof *h + (uint64_t)h->count * sizeof(game_record_t) == size) {
            break;
        }
        free(data);
        data = NULL;
        if (attempt == 1) {
            snprintf(error, error_size, "catalog download failed (%08lx)", (unsigned long)status);
            m->catalog_ok = false;
            return false;
        }
    }
    free_catalog(m);
    m->catalog_buf = data;
    m->count = h->count;
    m->cover_w = h->cover_w;
    m->cover_h = h->cover_h;
    m->games = (game_record_t *)(data + sizeof *h);
    for (uint32_t i = 0; i < m->count; i++) {
        game_record_t *g = &m->games[i];
        g->serial[sizeof g->serial - 1] = g->title[sizeof g->title - 1] = 0;
        g->region[sizeof g->region - 1] = g->release_date[sizeof g->release_date - 1] = 0;
        g->developer[sizeof g->developer - 1] = g->publisher[sizeof g->publisher - 1] = 0;
        g->genre[sizeof g->genre - 1] = g->file[sizeof g->file - 1] = 0;
        g->summary[sizeof g->summary - 1] = 0;
    }
    uint32_t alloc_n = m->count ? m->count : 1;
    m->covers = calloc(alloc_n, sizeof *m->covers);
    m->cover_lru = calloc(alloc_n, sizeof *m->cover_lru);
    m->cover_failed = calloc(alloc_n, sizeof *m->cover_failed);
    m->visible = calloc(alloc_n, sizeof *m->visible);
    if (!m->covers || !m->cover_lru || !m->cover_failed || !m->visible) {
        free_catalog(m);
        snprintf(error, error_size, "out of memory for menu tables");
        m->catalog_ok = false;
        return false;
    }
    m->catalog_ok = true;
    build_genre_list(m);
    rebuild_visible(m, m->last_title_id);
    schedule_covers(m, 0);
    return true;
}

static void cycle_timeout(menu_t *m, int dir)
{
    int n = (int)(sizeof TIMEOUT_CHOICES / sizeof *TIMEOUT_CHOICES);
    int idx = 0;
    for (int i = 0; i < n; i++) {
        if (TIMEOUT_CHOICES[i] == m->timeout_s) {
            idx = i;
            break;
        }
    }
    idx = (idx + dir + n) % n;
    m->timeout_s = TIMEOUT_CHOICES[idx];
    m->module->game_timeout_ms = m->timeout_s * 1000;
    save_state(m);
}

static void apply_nav_dir(menu_t *m, int dx, int dy)
{
    if (m->overlay == OVERLAY_INFO) {
        if (dy != 0) {
            m->info_scroll += dy;
            if (m->info_scroll < 0) {
                m->info_scroll = 0;
            }
            if (m->info_scroll > m->info_max_scroll) {
                m->info_scroll = m->info_max_scroll;
            }
        }
        return;
    }
    if (m->overlay == OVERLAY_SEARCH) {
        if (dx != 0) {
            m->kb_col = (m->kb_col + dx + 10) % 10;
        }
        if (dy != 0) {
            m->kb_row = (m->kb_row + dy + 4) % 4;
        }
        return;
    }
    if (m->overlay == OVERLAY_OPTIONS) {
        if (dy != 0) {
            m->option_sel = (m->option_sel + dy + OPT_COUNT) % OPT_COUNT;
        }
        return;
    }
    if (m->overlay == OVERLAY_CHEATS) {
        if (dy != 0 && m->cheat_record_count > 0) {
            int n = (int)m->cheat_record_count;
            m->cheat_sel = (m->cheat_sel + dy + n) % n;
            if (m->cheat_sel < m->cheat_top) {
                m->cheat_top = m->cheat_sel;
            }
            if (m->cheat_sel >= m->cheat_top + CHEAT_ROWS) {
                m->cheat_top = m->cheat_sel - CHEAT_ROWS + 1;
            }
            int max_top = n > CHEAT_ROWS ? n - CHEAT_ROWS : 0;
            if (m->cheat_top > max_top) {
                m->cheat_top = max_top;
            }
            if (m->cheat_top < 0) {
                m->cheat_top = 0;
            }
        }
        return;
    }
    if (!m->visible_count) {
        return;
    }
    if (m->view == VIEW_GRID) {
        if (dx != 0) {
            move_selection(m, dx, true);
        }
        if (dy != 0) {
            move_selection(m, dy * GRID_COLS, false);
        }
    } else if (m->view == VIEW_CAROUSEL) {
        if (dx != 0) {
            move_selection(m, dx, true);
        }
        if (dy != 0) {
            move_selection(m, dy * 5, false);
        }
    } else {
        int page = m->view == VIEW_COMPACT ? COMPACT_ROWS : LIST_ROWS;
        if (dy != 0) {
            move_selection(m, dy, true);
        }
        if (dx != 0) {
            move_selection(m, dx * page, false);
        }
    }
}

static void open_cheats_overlay(menu_t *m, SDL_Window *window)
{
    game_record_t *g = selected_game(m);
    if (!g) {
        return;
    }
    m->overlay = OVERLAY_CHEATS;
    m->cheat_sel = 0;
    m->cheat_top = 0;
    m->status[0] = 0;
    if (!m->cheat_loaded || m->cheat_vol != g->volume) {
        m->cheat_failed = false;
        render(m);
        SDL_UpdateWindowSurface(window);
        load_game_cheats(m, g->volume);
    }
}

static bool adjust_option(menu_t *m, int dir, bool is_activate, int *want_exit, SDL_Window *window)
{
    game_record_t *cur = selected_game(m);
    uint32_t keep = cur ? cur->title_id : m->last_title_id;
    char err[128];
    switch (m->option_sel) {
    case OPT_SEARCH:
        if (is_activate) {
            m->overlay = OVERLAY_SEARCH;
            return true;
        }
        return false;
    case OPT_CHEATS:
        if (is_activate && cur) {
            open_cheats_overlay(m, window);
            return true;
        }
        return false;
    case OPT_VNIC:
        if (cur) {
            if (m->global_vnic_off) {
                snprintf(m->status, sizeof m->status, "Virtual NIC disabled globally in netlaunch.txt");
                return true;
            }
            toggle_vnic_disabled(m, cur->title_id);
            save_state(m);
            snprintf(m->status, sizeof m->status, "Virtual NIC %s for %s",
                     is_vnic_disabled(m, cur->title_id) ? "disabled (Shield)" : "enabled", cur->title);
            return true;
        }
        return false;
    case OPT_VIEW:
        m->view = (view_mode_t)(((int)m->view + dir + VIEW_COUNT) % VIEW_COUNT);
        clamp_scroll(m);
        schedule_covers(m, 0);
        save_state(m);
        return true;
    case OPT_SORT:
        m->sort = (sort_mode_t)(((int)m->sort + dir + SORT_COUNT) % SORT_COUNT);
        rebuild_visible(m, keep);
        schedule_covers(m, 0);
        save_state(m);
        return true;
    case OPT_FILTER:
        m->filter = (filter_mode_t)(((int)m->filter + dir + FILTER_COUNT) % FILTER_COUNT);
        rebuild_visible(m, keep);
        schedule_covers(m, 0);
        return true;
    case OPT_REGION:
        m->region_filter = (region_filter_t)(((int)m->region_filter + dir + REG_COUNT) % REG_COUNT);
        rebuild_visible(m, keep);
        schedule_covers(m, 0);
        return true;
    case OPT_GENRE:
        if (m->genre_count > 0) {
            int n = m->genre_count + 1;
            m->genre_filter = (m->genre_filter + dir + n) % n;
            rebuild_visible(m, keep);
            schedule_covers(m, 0);
            return true;
        }
        return false;
    case OPT_LETTER:
        m->letter_filter = (m->letter_filter + dir + 28) % 28;
        rebuild_visible(m, keep);
        schedule_covers(m, 0);
        return true;
    case OPT_TIMEOUT:
        cycle_timeout(m, dir);
        return true;
    case OPT_DISCOVER:
        if (is_activate) {
            snprintf(m->status, sizeof m->status, "Scanning LAN for XND server...");
            render(m);
            SDL_UpdateWindowSurface(window);
            uint32_t srv_ip = 0;
            uint16_t srv_port = m->module->server_port ? m->module->server_port : 37100;
            uint32_t dflags = NETDISK_DISC_SERVER | (m->module->client_ip ? 0u : NETDISK_DISC_DHCP);
            int32_t rc = m->module->discover(dflags, &m->module->client_ip, &m->module->netmask,
                                             &m->module->gateway, &srv_ip, &srv_port);
            if (NT_SUCCESS(rc) && srv_ip) {
                snprintf(m->server, sizeof m->server, "%u.%u.%u.%u", srv_ip & 0xFFu, (srv_ip >> 8) & 0xFFu,
                         (srv_ip >> 16) & 0xFFu, (srv_ip >> 24) & 0xFFu);
                if (load_catalog(m, true, err, sizeof err)) {
                    snprintf(m->status, sizeof m->status, "Found %s (%lu games)", m->server, (unsigned long)m->count);
                    m->overlay = OVERLAY_NONE;
                } else {
                    snprintf(m->status, sizeof m->status, "Found %s, catalog err: %s", m->server, err);
                }
            } else {
                snprintf(m->status, sizeof m->status, "No XND server found on LAN (%08lx)", (unsigned long)rc);
            }
            return true;
        }
        return false;
    case OPT_RELOAD:
        if (is_activate) {
            snprintf(m->status, sizeof m->status, "Reloading game list from %s...", m->server);
            render(m);
            SDL_UpdateWindowSurface(window);
            if (load_catalog(m, true, err, sizeof err)) {
                snprintf(m->status, sizeof m->status, "Loaded %lu games", (unsigned long)m->count);
                m->overlay = OVERLAY_NONE;
            } else {
                snprintf(m->status, sizeof m->status, "%s", err);
            }
            return true;
        }
        return false;
    case OPT_RESET:
        if (!is_activate) {
            return false;
        }
        m->filter = FILTER_ALL;
        m->region_filter = REG_ALL;
        m->genre_filter = 0;
        m->letter_filter = 0;
        m->search[0] = 0;
        rebuild_visible(m, keep);
        schedule_covers(m, 0);
        snprintf(m->status, sizeof m->status, "Filters & search reset");
        return true;
    case OPT_UNLOAD:
        if (!is_activate) {
            return false;
        }
        *want_exit = 2;
        return true;
    case OPT_DASHBOARD:
        if (!is_activate) {
            return false;
        }
        *want_exit = 1;
        return true;
    default:
        return false;
    }
}

menu_choice_t run_menu(netdisk_t *module, const char *server, uint32_t *volume, uint32_t *patch_mask,
                       uint32_t *vnic_disabled, char *error, size_t error_size)
{
    if (patch_mask) {
        *patch_mask = 0;
    }
    menu_t m = {
        .module = module,
        .timeout_s = module->game_timeout_ms / 1000,
        .global_vnic_off = vnic_disabled && *vnic_disabled != 0,
    };
    if (server && server[0]) {
        strncpy(m.server, server, sizeof m.server - 1);
    }
    load_state(&m);

    if (SDL_Init(SDL_INIT_VIDEO) != 0 || TTF_Init() != 0) {
        snprintf(error, error_size, "SDL init failed: %s", SDL_GetError());
        return MENU_FAILED;
    }
    SDL_Window *window = SDL_CreateWindow("XND", SDL_WINDOWPOS_UNDEFINED, SDL_WINDOWPOS_UNDEFINED, SCREEN_W, SCREEN_H,
                                          SDL_WINDOW_SHOWN);
    m.screen = window ? SDL_GetWindowSurface(window) : NULL;
    m.font = TTF_OpenFont("D:\\DejaVuSans.ttf", 16);
    m.small = TTF_OpenFont("D:\\DejaVuSans.ttf", 13);
    m.bold = TTF_OpenFont("D:\\DejaVuSans-Bold.ttf", 18);
    m.large = TTF_OpenFont("D:\\DejaVuSans-Bold.ttf", 28);
    if (!m.screen || !m.font || !m.small || !m.bold || !m.large) {
        snprintf(error, error_size, "menu setup failed: %s", SDL_GetError());
        return MENU_FAILED;
    }

    char cat_err[128] = "";
    if (!load_catalog(&m, module->disk_size == 0, cat_err, sizeof cat_err)) {
        snprintf(m.status, sizeof m.status, "%s", cat_err);
    }

    render(&m);
    SDL_UpdateWindowSurface(window);
    if (SDL_InitSubSystem(SDL_INIT_GAMECONTROLLER) != 0) {
        snprintf(error, error_size, "controller init failed: %s", SDL_GetError());
        return MENU_FAILED;
    }

    menu_choice_t choice = MENU_FAILED;
    bool done = false, dirty = false;
    int held_dx = 0, held_dy = 0;
    int dpad_dx = 0, dpad_dy = 0;
    int stick_dx = 0, stick_dy = 0;
    int rstick_dy = 0;
    bool lt_down = false, rt_down = false;
    Uint32 hold_start = 0, next_repeat = 0;

    while (!done) {
        Uint32 now = SDL_GetTicks();
        SDL_Event e;
        while (SDL_PollEvent(&e)) {
            if (e.type == SDL_CONTROLLERDEVICEADDED) {
                SDL_GameControllerOpen(e.cdevice.which);
            } else if (e.type == SDL_CONTROLLERBUTTONDOWN) {
                switch (e.cbutton.button) {
                case SDL_CONTROLLER_BUTTON_DPAD_UP:
                    dpad_dy = -1;
                    break;
                case SDL_CONTROLLER_BUTTON_DPAD_DOWN:
                    dpad_dy = 1;
                    break;
                case SDL_CONTROLLER_BUTTON_DPAD_LEFT:
                    if (m.overlay == OVERLAY_OPTIONS) {
                        int exit_mode = 0;
                        if (adjust_option(&m, -1, false, &exit_mode, window)) {
                            dirty = true;
                        }
                    } else {
                        dpad_dx = -1;
                    }
                    break;
                case SDL_CONTROLLER_BUTTON_DPAD_RIGHT:
                    if (m.overlay == OVERLAY_OPTIONS) {
                        int exit_mode = 0;
                        if (adjust_option(&m, 1, false, &exit_mode, window)) {
                            dirty = true;
                        }
                    } else {
                        dpad_dx = 1;
                    }
                    break;
                case SDL_CONTROLLER_BUTTON_A:
                    if (!m.catalog_ok && m.overlay == OVERLAY_NONE) {
                        snprintf(m.status, sizeof m.status, "Connecting to %s...", m.server[0] ? m.server : "LAN");
                        render(&m);
                        SDL_UpdateWindowSurface(window);
                        if (load_catalog(&m, true, cat_err, sizeof cat_err)) {
                            m.status[0] = 0;
                        } else {
                            snprintf(m.status, sizeof m.status, "%s", cat_err);
                        }
                        dirty = true;
                    } else if (m.overlay == OVERLAY_SEARCH) {
                        char ch = KB_ROWS[m.kb_row][m.kb_col];
                        size_t len = strlen(m.search);
                        if (ch == '_') {
                            m.search[0] = 0;
                        } else if (ch == '<') {
                            if (len > 0) {
                                m.search[len - 1] = 0;
                            }
                        } else if (len + 1 < MAX_SEARCH) {
                            m.search[len] = ch;
                            m.search[len + 1] = 0;
                        }
                        rebuild_visible(&m, 0);
                        schedule_covers(&m, 0);
                        dirty = true;
                    } else if (m.overlay == OVERLAY_OPTIONS) {
                        int exit_mode = 0;
                        adjust_option(&m, 1, true, &exit_mode, window);
                        if (exit_mode == 1) {
                            choice = MENU_DASHBOARD;
                            done = true;
                        } else if (exit_mode == 2) {
                            choice = MENU_UNLOAD_DASHBOARD;
                            done = true;
                        }
                        dirty = true;
                    } else if (m.overlay == OVERLAY_CHEATS) {
                        game_record_t *g = selected_game(&m);
                        if (g && m.cheat_loaded && m.cheat_sel >= 0 && m.cheat_sel < (int)m.cheat_record_count &&
                            m.cheat_sel < 32) {
                            uint32_t mask = get_cheat_mask(&m, g->title_id);
                            uint32_t bit = 1u << m.cheat_sel;
                            uint32_t next_mask = mask ^ bit;
                            uint32_t ops = (next_mask & bit) ? enabled_mem_op_count(&m, next_mask) : 0;
                            if (ops > NETDISK_MAX_CHEAT_OPS) {
                                snprintf(m.status, sizeof m.status, "Cheat does not fit (%lu/%u memory ops)",
                                         (unsigned long)ops, (unsigned)NETDISK_MAX_CHEAT_OPS);
                            } else {
                                set_cheat_mask(&m, g->title_id, next_mask);
                                save_state(&m);
                                m.status[0] = 0;
                            }
                            dirty = true;
                        }
                    } else {
                        game_record_t *g = selected_game(&m);
                        if (g) {
                            uint32_t mask = get_cheat_mask(&m, g->title_id);
                            record_recent(&m, g->title_id);
                            save_state(&m);
                            *volume = g->volume;
                            if (patch_mask) {
                                *patch_mask = mask;
                            }
                            if (vnic_disabled) {
                                *vnic_disabled = (m.global_vnic_off || is_vnic_disabled(&m, g->title_id)) ? 1u : 0u;
                            }
                            if (mask) {
                                snprintf(m.status, sizeof m.status, "Applying cheats for %s...", g->title);
                                m.overlay = OVERLAY_NONE;
                                render(&m);
                                SDL_UpdateWindowSurface(window);
                                stage_memory_cheats(&m, g, mask);
                            } else {
                                m.module->cheat_count = 0;
                            }
                            snprintf(m.status, sizeof m.status, "Loading %s...", g->title);
                            m.overlay = OVERLAY_NONE;
                            render(&m);
                            SDL_UpdateWindowSurface(window);
                            choice = MENU_PLAY;
                            done = true;
                        }
                    }
                    break;
                case SDL_CONTROLLER_BUTTON_B:
                    if (m.overlay != OVERLAY_NONE) {
                        m.overlay = OVERLAY_NONE;
                        dirty = true;
                    }
                    break;
                case SDL_CONTROLLER_BUTTON_Y:
                    if (m.overlay == OVERLAY_SEARCH) {
                        m.search[0] = 0;
                        rebuild_visible(&m, 0);
                        schedule_covers(&m, 0);
                        dirty = true;
                    } else if (m.overlay == OVERLAY_INFO && m.catalog_ok) {
                        open_cheats_overlay(&m, window);
                        dirty = true;
                    } else if (m.overlay == OVERLAY_NONE && m.catalog_ok) {
                        m.view = (view_mode_t)(((int)m.view + 1) % VIEW_COUNT);
                        clamp_scroll(&m);
                        save_state(&m);
                        schedule_covers(&m, 0);
                        m.status[0] = 0;
                        dirty = true;
                    }
                    break;
                case SDL_CONTROLLER_BUTTON_X:
                    if (m.overlay == OVERLAY_SEARCH) {
                        size_t len = strlen(m.search);
                        if (len > 0) {
                            m.search[len - 1] = 0;
                            rebuild_visible(&m, 0);
                            schedule_covers(&m, 0);
                            dirty = true;
                        }
                    } else if (m.catalog_ok && m.overlay == OVERLAY_CHEATS) {
                        game_record_t *g = selected_game(&m);
                        if (g) {
                            set_cheat_mask(&m, g->title_id, 0);
                            save_state(&m);
                            snprintf(m.status, sizeof m.status, "Cleared cheats for %s", g->title);
                            dirty = true;
                        }
                    } else if (m.catalog_ok && m.overlay != OVERLAY_OPTIONS) {
                        game_record_t *g = selected_game(&m);
                        if (g) {
                            uint32_t id = g->title_id;
                            toggle_favorite(&m, id);
                            bool fav = is_favorite(&m, id);
                            snprintf(m.status, sizeof m.status, "%s %s", fav ? "Favorited" : "Unfavorited", g->title);
                            save_state(&m);
                            if (m.filter == FILTER_FAVORITES) {
                                rebuild_visible(&m, id);
                                schedule_covers(&m, 0);
                            }
                            dirty = true;
                        }
                    }
                    break;
                case SDL_CONTROLLER_BUTTON_LEFTSTICK:
                    if (m.catalog_ok) {
                        m.overlay = (m.overlay == OVERLAY_SEARCH) ? OVERLAY_NONE : OVERLAY_SEARCH;
                        dirty = true;
                    }
                    break;
                case SDL_CONTROLLER_BUTTON_LEFTSHOULDER: // White button -> Full Info
                    if (m.catalog_ok) {
                        if (m.overlay == OVERLAY_INFO) {
                            m.overlay = OVERLAY_NONE;
                        } else if (selected_game(&m)) {
                            m.overlay = OVERLAY_INFO;
                            m.info_scroll = 0;
                            schedule_covers(&m, 0);
                        }
                        dirty = true;
                    }
                    break;
                case SDL_CONTROLLER_BUTTON_RIGHTSHOULDER: // Black button -> Cycle Filter
                    if (m.catalog_ok && m.overlay == OVERLAY_NONE) {
                        game_record_t *g = selected_game(&m);
                        uint32_t keep = g ? g->title_id : m.last_title_id;
                        m.filter = (filter_mode_t)(((int)m.filter + 1) % FILTER_COUNT);
                        rebuild_visible(&m, keep);
                        schedule_covers(&m, 0);
                        m.status[0] = 0;
                        dirty = true;
                    }
                    break;
                case SDL_CONTROLLER_BUTTON_START:
                    if (m.overlay == OVERLAY_OPTIONS) {
                        m.overlay = OVERLAY_NONE;
                    } else {
                        m.overlay = OVERLAY_OPTIONS;
                    }
                    dirty = true;
                    break;
                case SDL_CONTROLLER_BUTTON_BACK:
                    if (m.overlay != OVERLAY_NONE) {
                        m.overlay = OVERLAY_NONE;
                        dirty = true;
                    } else {
                        choice = MENU_DASHBOARD;
                        done = true;
                    }
                    break;
                default:
                    break;
                }
            } else if (e.type == SDL_CONTROLLERBUTTONUP) {
                if (e.cbutton.button == SDL_CONTROLLER_BUTTON_DPAD_UP ||
                    e.cbutton.button == SDL_CONTROLLER_BUTTON_DPAD_DOWN) {
                    dpad_dy = 0;
                } else if (e.cbutton.button == SDL_CONTROLLER_BUTTON_DPAD_LEFT ||
                           e.cbutton.button == SDL_CONTROLLER_BUTTON_DPAD_RIGHT) {
                    dpad_dx = 0;
                }
            } else if (e.type == SDL_CONTROLLERAXISMOTION) {
                Sint16 v = e.caxis.value;
                switch (e.caxis.axis) {
                case SDL_CONTROLLER_AXIS_LEFTX:
                    if (v < -STICK_PRESS) {
                        stick_dx = -1;
                    } else if (v > STICK_PRESS) {
                        stick_dx = 1;
                    } else if (abs(v) < STICK_RELEASE) {
                        stick_dx = 0;
                    }
                    break;
                case SDL_CONTROLLER_AXIS_LEFTY:
                    if (v < -STICK_PRESS) {
                        stick_dy = -1;
                    } else if (v > STICK_PRESS) {
                        stick_dy = 1;
                    } else if (abs(v) < STICK_RELEASE) {
                        stick_dy = 0;
                    }
                    break;
                case SDL_CONTROLLER_AXIS_RIGHTY:
                    if (v < -STICK_PRESS) {
                        rstick_dy = -1;
                    } else if (v > STICK_PRESS) {
                        rstick_dy = 1;
                    } else if (abs(v) < STICK_RELEASE) {
                        rstick_dy = 0;
                    }
                    break;
                case SDL_CONTROLLER_AXIS_TRIGGERLEFT:
                    if (!lt_down && v > TRIG_PRESS) {
                        lt_down = true;
                        if (m.overlay == OVERLAY_NONE && m.catalog_ok) {
                            trigger_jump(&m, -1);
                            dirty = true;
                        }
                    } else if (lt_down && v < TRIG_RELEASE) {
                        lt_down = false;
                    }
                    break;
                case SDL_CONTROLLER_AXIS_TRIGGERRIGHT:
                    if (!rt_down && v > TRIG_PRESS) {
                        rt_down = true;
                        if (m.overlay == OVERLAY_NONE && m.catalog_ok) {
                            trigger_jump(&m, 1);
                            dirty = true;
                        }
                    } else if (rt_down && v < TRIG_RELEASE) {
                        rt_down = false;
                    }
                    break;
                default:
                    break;
                }
            }
        }

        int ndx = dpad_dx ? dpad_dx : stick_dx;
        int ndy = dpad_dy ? dpad_dy : (stick_dy ? stick_dy : (m.overlay == OVERLAY_INFO ? rstick_dy : 0));
        if (ndx != held_dx || ndy != held_dy) {
            held_dx = ndx;
            held_dy = ndy;
            if (held_dx || held_dy) {
                if (m.overlay == OVERLAY_OPTIONS && held_dx != 0) {
                    int exit_mode = 0;
                    adjust_option(&m, held_dx, false, &exit_mode, window);
                } else {
                    apply_nav_dir(&m, held_dx, held_dy);
                }
                hold_start = now;
                next_repeat = now + REPEAT_DELAY_MS;
                dirty = true;
            }
        } else if ((held_dx || held_dy) && SDL_TICKS_PASSED(now, next_repeat)) {
            if (m.overlay == OVERLAY_OPTIONS && held_dx != 0) {
                int exit_mode = 0;
                adjust_option(&m, held_dx, false, &exit_mode, window);
                next_repeat = now + 180;
            } else {
                bool short_list = m.overlay == OVERLAY_OPTIONS || m.overlay == OVERLAY_SEARCH;
                for (int i = 0; i < REPEAT_MAX_STEPS && SDL_TICKS_PASSED(now, next_repeat); i++) {
                    apply_nav_dir(&m, held_dx, held_dy);
                    Uint32 elapsed = short_list ? 0 : next_repeat - hold_start;
                    next_repeat += elapsed > 2000 ? REPEAT_FAST_MS : (elapsed > 1000 ? REPEAT_MED_MS : REPEAT_SLOW_MS);
                }
                if (SDL_TICKS_PASSED(now, next_repeat)) {
                    next_repeat = now;
                }
            }
            dirty = true;
        }

        if (m.jump_badge[0] && SDL_TICKS_PASSED(now, m.jump_badge_until)) {
            m.jump_badge[0] = 0;
            dirty = true;
        }

        if (dirty && !done) {
            render(&m);
            SDL_UpdateWindowSurface(window);
            dirty = false;
        }

        if (!done && m.catalog_ok && m.cover_pending && !held_dx && !held_dy && SDL_TICKS_PASSED(now, m.cover_ready_at)) {
            if (fetch_one_visible_cover(&m)) {
                dirty = true;
            } else if (!has_missing_visible_cover(&m)) {
                m.cover_pending = false;
            }
        }

        SDL_Delay(16);
    }

    free_catalog(&m);
    TTF_CloseFont(m.font);
    TTF_CloseFont(m.small);
    TTF_CloseFont(m.bold);
    TTF_CloseFont(m.large);
    SDL_DestroyWindow(window);
    TTF_Quit();
    SDL_Quit();
    usbh_core_deinit();
    return choice;
}
