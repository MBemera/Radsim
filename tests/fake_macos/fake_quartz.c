/* A fake CoreGraphics + CoreFoundation for testing radsim/computer/macos.py
 * on Linux. It exports the same C symbols the backend calls through ctypes,
 * so argument and return types (CGPoint by value, CF globals) are checked
 * for real. Every posted event is logged for the test to read back.
 * Build: cc -shared -fPIC -o libfakequartz.so fake_quartz.c
 * Add -DNO_DISPLAY_IMAGE to drop CGDisplayCreateImage (like newer macOS).
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef struct { double x, y; } CGPoint;

enum { T_EVENT = 1, T_IMAGE, T_PROVIDER, T_DATA, T_ARRAY, T_DICT, T_NUMBER, T_STRING };

typedef struct {
    int tag;
    uint32_t type; double x, y; uint32_t button; int64_t click_state;
    uint16_t keycode; bool down; uint64_t flags;
    uint16_t text[8]; unsigned long text_len;
    int32_t wheel1, wheel2;
} Event;

typedef struct { int tag; size_t w, h; unsigned char *px; } Image;
typedef struct { int tag; Image *image; } Provider;
typedef struct { int tag; unsigned char *bytes; long len; } Data;
typedef struct { int tag; int value; } Number;
typedef struct { int tag; const char *text; } String;
typedef struct { int tag; Number layer; String owner; String name; } Dict;
typedef struct { int tag; long count; Dict items[4]; } Array;

/* CF keys exported as globals, as in CoreGraphics. */
static String key_layer = {T_STRING, "kCGWindowLayer"};
static String key_owner = {T_STRING, "kCGWindowOwnerName"};
static String key_name = {T_STRING, "kCGWindowName"};
const void *kCGWindowLayer = &key_layer;
const void *kCGWindowOwnerName = &key_owner;
const void *kCGWindowName = &key_name;

static Event log_[4096];
static int log_count = 0;
static int releases = 0;
static int image_seed = 0;
static int image_null = 0;
static int held[256];
static CGPoint pointer = {0, 0};
static const char *front_owner = "Terminal";
static const char *front_name = "zsh";

/* -- test controls -- */
int fake_log_count(void) { return log_count; }
void fake_log_get(int i, Event *out) { *out = log_[i]; }
void fake_reset(void) { log_count = 0; releases = 0; memset(held, 0, sizeof held); }
int fake_release_count(void) { return releases; }
void fake_set_image_seed(int seed) { image_seed = seed; }
void fake_set_image_null(int on) { image_null = on; }
void fake_hold(int key, int down) { held[key & 255] = down; }
void fake_set_front(const char *owner, const char *name) { front_owner = owner; front_name = name; }
int fake_sizeof_event(void) { return (int)sizeof(Event); }

/* -- displays -- */
uint32_t CGMainDisplayID(void) { return 7; }
size_t CGDisplayPixelsWide(uint32_t d) { return d == 7 ? 4 : 0; }   /* points */
size_t CGDisplayPixelsHigh(uint32_t d) { return d == 7 ? 3 : 0; }

/* -- events -- */
static Event *new_event(void) { Event *e = calloc(1, sizeof(Event)); e->tag = T_EVENT; return e; }
void *CGEventCreateMouseEvent(void *src, uint32_t type, CGPoint at, uint32_t button) {
    Event *e = new_event(); e->type = type; e->x = at.x; e->y = at.y; e->button = button;
    if (type == 5) pointer = at;
    return e;
}
void *CGEventCreateKeyboardEvent(void *src, uint16_t key, bool down) {
    Event *e = new_event(); e->type = down ? 10 : 11; e->keycode = key; e->down = down; return e;
}
void CGEventKeyboardSetUnicodeString(void *ev, unsigned long n, const uint16_t *s) {
    Event *e = ev; e->text_len = n; for (unsigned long i = 0; i < n && i < 8; i++) e->text[i] = s[i];
}
void CGEventSetFlags(void *ev, uint64_t flags) { ((Event *)ev)->flags = flags; }
void CGEventSetIntegerValueField(void *ev, uint32_t field, int64_t value) {
    if (field == 1) ((Event *)ev)->click_state = value;
}
void *CGEventCreateScrollWheelEvent2(void *src, uint32_t unit, uint32_t count, int32_t w1, int32_t w2, int32_t w3) {
    Event *e = new_event(); e->type = 22; e->wheel1 = w1; e->wheel2 = w2; return e;
}
void CGEventPost(uint32_t tap, void *ev) { if (log_count < 4096) log_[log_count++] = *(Event *)ev; }
void *CGEventCreate(void *src) { return new_event(); }
CGPoint CGEventGetLocation(void *ev) { return pointer; }
bool CGEventSourceKeyState(int32_t state, uint16_t key) { return held[key & 255] != 0; }

/* -- capture: 8x6 pixels for a 4x3 point display (Retina 2x) -- */
#ifndef NO_DISPLAY_IMAGE
void *CGDisplayCreateImage(uint32_t d) {
    if (image_null) return NULL;
    Image *im = calloc(1, sizeof(Image)); im->tag = T_IMAGE; im->w = 8; im->h = 6;
    im->px = calloc(8 * 6 * 4, 1);
    for (int i = 0; i < 8 * 6; i++) { im->px[i * 4] = (unsigned char)(i + image_seed); im->px[i * 4 + 1] = 0x22; im->px[i * 4 + 2] = 0x33; }
    return im;
}
#endif
size_t CGImageGetWidth(void *im) { return ((Image *)im)->w; }
size_t CGImageGetHeight(void *im) { return ((Image *)im)->h; }
size_t CGImageGetBytesPerRow(void *im) { return ((Image *)im)->w * 4; }
size_t CGImageGetBitsPerPixel(void *im) { return 32; }
void *CGImageGetDataProvider(void *im) { Provider *p = calloc(1, sizeof(Provider)); p->tag = T_PROVIDER; p->image = im; return p; }
void *CGDataProviderCopyData(void *pv) {
    Provider *p = pv; Data *d = calloc(1, sizeof(Data)); d->tag = T_DATA;
    d->len = (long)(p->image->w * p->image->h * 4); d->bytes = malloc(d->len); memcpy(d->bytes, p->image->px, d->len);
    free(p);
    return d;
}
const void *CFDataGetBytePtr(void *d) { return ((Data *)d)->bytes; }
long CFDataGetLength(void *d) { return ((Data *)d)->len; }

/* -- window list -- */
void *CGWindowListCopyWindowInfo(uint32_t option, uint32_t relative) {
    Array *a = calloc(1, sizeof(Array)); a->tag = T_ARRAY; a->count = 3;
    a->items[0] = (Dict){T_DICT, {T_NUMBER, 25}, {T_STRING, "Window Server"}, {T_STRING, "Menubar"}};
    a->items[1] = (Dict){T_DICT, {T_NUMBER, 0}, {T_STRING, front_owner}, {T_STRING, front_name}};
    a->items[2] = (Dict){T_DICT, {T_NUMBER, 0}, {T_STRING, "Finder"}, {T_STRING, ""}};
    return a;
}
long CFArrayGetCount(void *a) { return ((Array *)a)->count; }
const void *CFArrayGetValueAtIndex(void *a, long i) { return &((Array *)a)->items[i]; }
const void *CFDictionaryGetValue(void *dv, const void *key) {
    Dict *d = dv;
    if (key == kCGWindowLayer) return &d->layer;
    if (key == kCGWindowOwnerName) return d->owner.text ? &d->owner : NULL;
    if (key == kCGWindowName) return (d->name.text && d->name.text[0]) ? &d->name : NULL;
    return NULL;
}
bool CFNumberGetValue(void *n, long type, void *out) { if (type != 9) return false; *(int *)out = ((Number *)n)->value; return true; }
bool CFStringGetCString(void *s, char *buf, long size, uint32_t enc) {
    const char *t = ((String *)s)->text; if ((long)strlen(t) + 1 > size) return false; strcpy(buf, t); return true;
}

void CFRelease(void *obj) {
    int tag = *(int *)obj;
    releases++;
    if (tag == T_IMAGE) free(((Image *)obj)->px);
    if (tag == T_DATA) free(((Data *)obj)->bytes);
    free(obj);
}
