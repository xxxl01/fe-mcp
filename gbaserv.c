// Headless GBA server over stdin/stdout (libmgba). One command per line.
//   run N | key MASK HOLD RELEASE | read HEXADDR LEN | shot PATH | save PATH | snap PATH | load PATH | sav PATH
// save/snap write mGBA savestates (with the cartridge save inside; snap adds the picture, as the mGBA
// emulator does); sav puts a cartridge save file (.sav) in the slot without ever writing back to it.
// Every command answers one line: "ok [hex]" or "err <reason>".
#include <mgba/core/core.h>
#include <mgba/core/config.h>
#include <mgba/core/log.h>
#include <mgba/core/serialize.h>
#include <mgba-util/vfs.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void nolog(struct mLogger* l, int c, enum mLogLevel lv, const char* f, va_list a) {}
static struct mLogger lg = {.log = nolog};

int main(int argc, char** argv) {
    if (argc != 2) { fprintf(stderr, "usage: gbaserv ROM\n"); return 2; }
    mLogSetDefaultLogger(&lg);
    struct mCore* core = mCoreFind(argv[1]);
    if (!core) { fprintf(stderr, "no core\n"); return 1; }
    core->init(core);
    mCoreInitConfig(core, NULL);
    unsigned w, h; core->desiredVideoDimensions(core, &w, &h);
    color_t* buf = calloc(w * h, sizeof(color_t));
    core->setVideoBuffer(core, buf, w);
    if (!mCoreLoadFile(core, argv[1])) { fprintf(stderr, "load fail\n"); return 1; }
    core->reset(core);
    char line[4096];
    while (fgets(line, sizeof line, stdin)) {
        char cmd[16] = {0}, path[3900] = {0};
        unsigned a = 0, b = 0, c = 0;
        line[strcspn(line, "\n")] = 0;
        sscanf(line, "%15s", cmd);
        if (!strcmp(cmd, "run") && sscanf(line, "%*s %u", &a) == 1) {
            while (a--) core->runFrame(core);
            puts("ok");
        } else if (!strcmp(cmd, "key") && sscanf(line, "%*s %u %u %u", &a, &b, &c) == 3) {
            core->setKeys(core, a); while (b--) core->runFrame(core);
            core->setKeys(core, 0); while (c--) core->runFrame(core);
            puts("ok");
        } else if (!strcmp(cmd, "read") && sscanf(line, "%*s %x %u", &a, &b) == 2) {
            fputs("ok ", stdout);
            for (unsigned i = 0; i < b; i++) printf("%02x", core->busRead8(core, a + i) & 0xFF);
            putchar('\n');
        } else if (!strcmp(cmd, "shot") && sscanf(line, "%*s %3899[^\n]", path) == 1) {
            FILE* f = fopen(path, "wb");
            if (!f) puts("err open");
            else {
                fprintf(f, "P6\n%u %u\n255\n", w, h);
                for (unsigned i = 0; i < w * h; i++) { unsigned v = buf[i]; fputc(v & 0xFF, f); fputc((v >> 8) & 0xFF, f); fputc((v >> 16) & 0xFF, f); }
                fclose(f); puts("ok");
            }
        } else if ((!strcmp(cmd, "save") || !strcmp(cmd, "snap")) && sscanf(line, "%*s %3899[^\n]", path) == 1) {
            int flags = SAVESTATE_SAVEDATA | SAVESTATE_RTC | (cmd[1] == 'n' ? SAVESTATE_SCREENSHOT : 0);
            struct VFile* vf = VFileOpen(path, O_CREAT | O_TRUNC | O_RDWR);
            puts(vf && mCoreSaveStateNamed(core, vf, flags) ? "ok" : "err save");
            if (vf) vf->close(vf);
        } else if (!strcmp(cmd, "load") && sscanf(line, "%*s %3899[^\n]", path) == 1) {
            struct VFile* vf = VFileOpen(path, O_RDONLY);
            puts(vf && mCoreLoadStateNamed(core, vf, SAVESTATE_SAVEDATA | SAVESTATE_RTC) ? "ok" : "err load");
            if (vf) vf->close(vf);
        } else if (!strcmp(cmd, "sav") && sscanf(line, "%*s %3899[^\n]", path) == 1) {
            static unsigned char sram[0x20000];
            FILE* f = fopen(path, "rb");
            size_t n = f ? fread(sram, 1, sizeof sram, f) : 0;
            if (f) fclose(f);
            struct VFile* vf = n ? VFileMemChunk(sram, n) : NULL; /* a copy in memory: the file stays as it is */
            if (vf && core->loadSave(core, vf)) { core->reset(core); puts("ok"); }
            else puts("err sav");
        } else puts("err bad command");
        fflush(stdout);
    }
    core->deinit(core); return 0;
}
