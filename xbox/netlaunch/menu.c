#include <SDL.h>
#include <SDL_ttf.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <xboxkrnl/xboxkrnl.h>

#include "../netdisk/netdisk.h"
#include "menu.h"

#define CATALOG_MAGIC 0x31434C4Eu
#define SCREEN_W 640
#define SCREEN_H 480
#define LIST_X 40
#define LIST_Y 74
#define LIST_W 236
#define ROW_H 26
#define LIST_ROWS 14
#define PANEL_X 296
#define COVER_SHOWN_W 144
#define COVER_SHOWN_H 204
#define REPEAT_DELAY_MS 400
#define REPEAT_RATE_MS 110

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

typedef struct {
    netdisk_t *module;
    game_record_t *games;
    uint32_t count;
    uint16_t cover_w, cover_h;
    SDL_Surface **covers;
    SDL_Surface *screen;
    TTF_Font *font;
    TTF_Font *small;
    TTF_Font *bold;
    int selected;
    int top;
    const char *server;
    char status[128];
} menu_t;

static const SDL_Color WHITE = {0xF2, 0xF2, 0xF2, 0xFF};
static const SDL_Color DIM = {0x9A, 0xA4, 0xAE, 0xFF};
static const SDL_Color ACCENT = {0x9B, 0xE5, 0x4A, 0xFF};
static const SDL_Color DARK = {0x10, 0x14, 0x18, 0xFF};

static Uint32 rgb(SDL_Surface *s, SDL_Color c)
{
    return SDL_MapRGB(s->format, c.r, c.g, c.b);
}

static int draw_text(menu_t *m, TTF_Font *font, const char *text, int x, int y, SDL_Color color, int max_w)
{
    if (!text[0]) {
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

static int draw_wrapped(menu_t *m, TTF_Font *font, const char *text, int x, int y, int max_w, int max_y,
                        SDL_Color color)
{
    char line[256];
    size_t used = 0;
    const char *p = text;
    int line_h = TTF_FontLineSkip(font);
    while (*p && y + line_h <= max_y) {
        const char *word_end = p;
        while (*word_end && *word_end != ' ' && *word_end != '\n') {
            word_end++;
        }
        size_t word = (size_t)(word_end - p);
        char candidate[256];
        int w = max_w + 1;
        if (used + word + 2 < sizeof candidate) {
            snprintf(candidate, sizeof candidate, "%.*s%s%.*s", (int)used, line, used ? " " : "", (int)word, p);
            TTF_SizeUTF8(font, candidate, &w, NULL);
        }
        if (w > max_w && used) {
            line[used] = 0;
            draw_text(m, font, line, x, y, color, max_w);
            y += line_h;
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
        bool newline = *p == '\n';
        while (*p == ' ' || *p == '\n') {
            p++;
        }
        if (newline && used) {
            line[used] = 0;
            draw_text(m, font, line, x, y, color, max_w);
            y += line_h;
            used = 0;
        }
    }
    if (used && y + line_h <= max_y) {
        line[used] = 0;
        draw_text(m, font, line, x, y, color, max_w);
        y += line_h;
    }
    return y;
}

static SDL_Surface *cover_for(menu_t *m, int index)
{
    if (m->covers[index] || !m->games[index].cover_bytes) {
        return m->covers[index];
    }
    uint32_t bytes = (uint32_t)m->cover_w * m->cover_h * 4;
    if (m->games[index].cover_bytes != bytes) {
        return NULL;
    }
    SDL_Surface *s = SDL_CreateRGBSurfaceWithFormat(0, m->cover_w, m->cover_h, 32, SDL_PIXELFORMAT_ARGB8888);
    if (!s) {
        return NULL;
    }
    SDL_LockSurface(s);
    int32_t status = m->module->fetch(NETDISK_COVER_VOLUME | m->games[index].volume, 0, s->pixels, bytes);
    SDL_UnlockSurface(s);
    if (!NT_SUCCESS(status)) {
        SDL_FreeSurface(s);
        snprintf(m->status, sizeof m->status, "Cover download failed (%08lx)", (unsigned long)status);
        return NULL;
    }
    for (uint32_t i = 0; i < m->count; i++) {
        if (m->covers[i] && (i + 8 < (uint32_t)index || i > (uint32_t)index + 8)) {
            SDL_FreeSurface(m->covers[i]);
            m->covers[i] = NULL;
        }
    }
    m->covers[index] = s;
    return s;
}

static void format_size(uint64_t bytes, char *out, size_t n)
{
    unsigned mib = (unsigned)(bytes >> 20);
    snprintf(out, n, "%u.%u GB", mib / 1024, (mib % 1024) * 10 / 1024);
}

static void render(menu_t *m)
{
    SDL_Surface *s = m->screen;
    SDL_FillRect(s, NULL, rgb(s, DARK));
    SDL_Rect band = {0, 0, SCREEN_W, 58};
    SDL_FillRect(s, &band, SDL_MapRGB(s->format, 0x1C, 0x24, 0x2C));
    draw_text(m, m->bold, "Netloader", LIST_X, 18, ACCENT, 200);
    char header[96];
    snprintf(header, sizeof header, "%lu games on %s", (unsigned long)m->count, m->server);
    draw_text(m, m->small, header, 200, 24, DIM, 400);

    for (int row = 0; row < LIST_ROWS && m->top + row < (int)m->count; row++) {
        int i = m->top + row;
        int y = LIST_Y + row * ROW_H;
        if (i == m->selected) {
            SDL_Rect r = {LIST_X - 8, y - 2, LIST_W + 12, ROW_H};
            SDL_FillRect(s, &r, SDL_MapRGB(s->format, 0x3A, 0x6B, 0x1E));
        }
        draw_text(m, m->font, m->games[i].title, LIST_X, y, i == m->selected ? WHITE : DIM, LIST_W);
    }
    if (m->count > LIST_ROWS) {
        char pos[32];
        snprintf(pos, sizeof pos, "%d / %lu", m->selected + 1, (unsigned long)m->count);
        draw_text(m, m->small, pos, LIST_X, LIST_Y + LIST_ROWS * ROW_H + 4, DIM, LIST_W);
    }

    if (m->count) {
        game_record_t *g = &m->games[m->selected];
        SDL_Rect cover_rect = {PANEL_X, LIST_Y, COVER_SHOWN_W, COVER_SHOWN_H};
        SDL_Surface *cover = cover_for(m, m->selected);
        if (cover) {
            SDL_BlitScaled(cover, NULL, s, &cover_rect);
        } else {
            SDL_FillRect(s, &cover_rect, SDL_MapRGB(s->format, 0x26, 0x2E, 0x36));
            draw_text(m, m->small, "No cover", PANEL_X + 40, LIST_Y + 92, DIM, COVER_SHOWN_W);
        }
        int x = PANEL_X + COVER_SHOWN_W + 14;
        int w = SCREEN_W - 40 - x;
        int y = draw_wrapped(m, m->bold, g->title, x, LIST_Y, w, LIST_Y + 80, WHITE);
        char line[160];
        y += 4;
        if (g->release_date[0]) {
            y += draw_text(m, m->small, g->release_date, x, y, DIM, w);
        }
        if (g->region[0]) {
            y += draw_text(m, m->small, g->region, x, y, DIM, w);
        }
        if (g->genre[0]) {
            y = draw_wrapped(m, m->small, g->genre, x, y, w, y + 40, ACCENT);
        }
        snprintf(line, sizeof line, "%s", g->serial);
        y += draw_text(m, m->small, line, x, y, DIM, w);
        format_size(g->size, line, sizeof line);
        draw_text(m, m->small, line, x, y, DIM, w);

        int py = LIST_Y + COVER_SHOWN_H + 10;
        int pw = SCREEN_W - 40 - PANEL_X;
        if (g->developer[0] || g->publisher[0]) {
            snprintf(line, sizeof line, "%s%s%s", g->developer,
                     g->developer[0] && g->publisher[0] && strcmp(g->developer, g->publisher) ? " / " : "",
                     strcmp(g->developer, g->publisher) ? g->publisher : "");
            py = draw_wrapped(m, m->small, line, PANEL_X, py, pw, py + 40, WHITE);
        }
        draw_wrapped(m, m->small, g->summary[0] ? g->summary : g->file, PANEL_X, py + 2, pw, SCREEN_H - 50, DIM);
    } else {
        draw_text(m, m->font, "The server has no games.", PANEL_X, LIST_Y, DIM, 300);
    }

    SDL_Rect footer = {0, SCREEN_H - 40, SCREEN_W, 40};
    SDL_FillRect(s, &footer, SDL_MapRGB(s->format, 0x1C, 0x24, 0x2C));
    draw_text(m, m->small, m->status[0] ? m->status : "A  Play      Back  Dashboard", LIST_X, SCREEN_H - 30,
              m->status[0] ? ACCENT : DIM, SCREEN_W - 80);
}

static void move(menu_t *m, int delta)
{
    if (!m->count) {
        return;
    }
    int next = m->selected + delta;
    if (next < 0) {
        next = delta == -1 ? (int)m->count - 1 : 0;
    }
    if (next >= (int)m->count) {
        next = delta == 1 ? 0 : (int)m->count - 1;
    }
    m->selected = next;
    if (m->selected < m->top) {
        m->top = m->selected;
    }
    if (m->selected >= m->top + LIST_ROWS) {
        m->top = m->selected - LIST_ROWS + 1;
    }
    m->status[0] = 0;
}

static bool load_catalog(menu_t *m, char *error, size_t error_size)
{
    netdisk_t *mod = m->module;
    if (mod->disk_size < sizeof(catalog_header_t) || mod->disk_size > 16u * 1024 * 1024) {
        snprintf(error, error_size, "catalog size %lu is not plausible", (unsigned long)mod->disk_size);
        return false;
    }
    uint32_t size = (uint32_t)mod->disk_size;
    uint8_t *data = malloc(size);
    if (!data) {
        snprintf(error, error_size, "out of memory for the catalog");
        return false;
    }
    int32_t status = mod->fetch(NETDISK_CATALOG_VOLUME, 0, data, size);
    catalog_header_t *h = (catalog_header_t *)data;
    if (!NT_SUCCESS(status) || h->magic != CATALOG_MAGIC || h->record_size != sizeof(game_record_t) ||
        sizeof *h + (uint64_t)h->count * sizeof(game_record_t) != size) {
        snprintf(error, error_size, "catalog download failed (%08lx)", (unsigned long)status);
        free(data);
        return false;
    }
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
    m->covers = calloc(m->count ? m->count : 1, sizeof *m->covers);
    return m->covers != NULL;
}

menu_choice_t run_menu(netdisk_t *module, const char *server, uint32_t *volume, char *error, size_t error_size)
{
    menu_t m = {.module = module, .server = server};
    if (!load_catalog(&m, error, error_size)) {
        return MENU_FAILED;
    }
    if (SDL_Init(SDL_INIT_VIDEO | SDL_INIT_GAMECONTROLLER) != 0 || TTF_Init() != 0) {
        snprintf(error, error_size, "SDL init failed: %s", SDL_GetError());
        return MENU_FAILED;
    }
    SDL_Window *window = SDL_CreateWindow("Netloader", SDL_WINDOWPOS_UNDEFINED, SDL_WINDOWPOS_UNDEFINED, SCREEN_W,
                                          SCREEN_H, SDL_WINDOW_SHOWN);
    m.screen = window ? SDL_GetWindowSurface(window) : NULL;
    m.font = TTF_OpenFont("D:\\DejaVuSans.ttf", 17);
    m.small = TTF_OpenFont("D:\\DejaVuSans.ttf", 14);
    m.bold = TTF_OpenFont("D:\\DejaVuSans-Bold.ttf", 19);
    if (!m.screen || !m.font || !m.small || !m.bold) {
        snprintf(error, error_size, "menu setup failed: %s", SDL_GetError());
        return MENU_FAILED;
    }

    menu_choice_t choice = MENU_FAILED;
    bool done = false, dirty = true;
    int held = 0;
    Uint32 next_repeat = 0;
    while (!done) {
        SDL_Event e;
        while (SDL_PollEvent(&e)) {
            if (e.type == SDL_CONTROLLERDEVICEADDED) {
                SDL_GameControllerOpen(e.cdevice.which);
            } else if (e.type == SDL_CONTROLLERBUTTONDOWN) {
                switch (e.cbutton.button) {
                case SDL_CONTROLLER_BUTTON_DPAD_UP:
                    held = -1;
                    break;
                case SDL_CONTROLLER_BUTTON_DPAD_DOWN:
                    held = 1;
                    break;
                case SDL_CONTROLLER_BUTTON_DPAD_LEFT:
                    move(&m, -LIST_ROWS);
                    dirty = true;
                    break;
                case SDL_CONTROLLER_BUTTON_DPAD_RIGHT:
                    move(&m, LIST_ROWS);
                    dirty = true;
                    break;
                case SDL_CONTROLLER_BUTTON_A:
                case SDL_CONTROLLER_BUTTON_START:
                    if (m.count) {
                        *volume = m.games[m.selected].volume;
                        snprintf(m.status, sizeof m.status, "Loading %s...", m.games[m.selected].title);
                        render(&m);
                        SDL_UpdateWindowSurface(window);
                        choice = MENU_PLAY;
                        done = true;
                    }
                    break;
                case SDL_CONTROLLER_BUTTON_BACK:
                    choice = MENU_DASHBOARD;
                    done = true;
                    break;
                default:
                    break;
                }
                if (held) {
                    move(&m, held);
                    next_repeat = SDL_GetTicks() + REPEAT_DELAY_MS;
                    dirty = true;
                }
            } else if (e.type == SDL_CONTROLLERBUTTONUP && (e.cbutton.button == SDL_CONTROLLER_BUTTON_DPAD_UP ||
                                                            e.cbutton.button == SDL_CONTROLLER_BUTTON_DPAD_DOWN)) {
                held = 0;
            }
        }
        if (held && SDL_TICKS_PASSED(SDL_GetTicks(), next_repeat)) {
            move(&m, held);
            next_repeat = SDL_GetTicks() + REPEAT_RATE_MS;
            dirty = true;
        }
        if (dirty && !done) {
            render(&m);
            SDL_UpdateWindowSurface(window);
            dirty = false;
        }
        SDL_Delay(16);
    }
    return choice;
}
