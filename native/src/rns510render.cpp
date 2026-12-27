// rns510render.cpp -- drawing for the firmware menus (hmi_firmware.HmiSkin.render):
// skin images laid over the screen picture in place.
#include "rns510core.h"

#include <string.h>

// Pillow's ImagingAlphaComposite (libImaging/AlphaComposite.c), the same
// integer arithmetic, so the pixels are exactly those of
// PIL.Image.alpha_composite: a source alpha of 0 keeps the screen pixel, 255
// gives the source pixel.
#define RC_PRECISION_BITS 7
#define RC_SHIFTFORDIV255(a) ((((a) >> 8) + (a)) >> 8)

namespace {
// coef1 and the output alpha depend only on (source alpha, screen alpha):
// computed once, the same divisions as Pillow's.
struct BlendTables {
    uint16_t coef1[256][256];
    uint8_t alpha[256][256];
    BlendTables() {
        for (uint32_t sa = 1; sa < 256; ++sa)
            for (uint32_t da = 0; da < 256; ++da) {
                const uint32_t outa255 = sa * 255 + da * (255 - sa);
                coef1[sa][da] = (uint16_t)(sa * 255 * 255 * (1u << RC_PRECISION_BITS) / outa255);
                alpha[sa][da] = (uint8_t)RC_SHIFTFORDIV255(outa255 + 0x80);
            }
    }
};
const BlendTables& tables() {
    static const BlendTables t;
    return t;
}
}  // namespace

extern "C" RC_API void rc_alpha_over(uint8_t* dst, int32_t dw, int32_t dh, const uint8_t* src, int32_t sw,
                                     int32_t sh, int32_t x, int32_t y) {
    const BlendTables& tb = tables();
    const int32_t x0 = x > 0 ? x : 0, y0 = y > 0 ? y : 0;
    const int32_t x1 = x + sw < dw ? x + sw : dw, y1 = y + sh < dh ? y + sh : dh;
    for (int32_t yy = y0; yy < y1; ++yy) {
        uint8_t* d = dst + ((size_t)yy * dw + x0) * 4;
        const uint8_t* s = src + ((size_t)(yy - y) * sw + (x0 - x)) * 4;
        for (int32_t xx = x0; xx < x1; ++xx, d += 4, s += 4) {
            const uint32_t sa = s[3];
            if (sa == 0)
                continue;
            if (sa == 255) {
                memcpy(d, s, 4);
                continue;
            }
            const uint32_t da = d[3];
            const uint32_t coef1 = tb.coef1[sa][da];
            const uint32_t coef2 = 255 * (1u << RC_PRECISION_BITS) - coef1;
            for (int c = 0; c < 3; ++c) {
                const uint32_t t = s[c] * coef1 + d[c] * coef2 + (0x80u << RC_PRECISION_BITS);
                d[c] = (uint8_t)(RC_SHIFTFORDIV255(t) >> RC_PRECISION_BITS);
            }
            d[3] = tb.alpha[sa][da];
        }
    }
}
