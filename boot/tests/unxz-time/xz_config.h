/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Just enough to build the kernel's own lib/xz as a normal program */
#ifndef XZ_CONFIG_H
#define XZ_CONFIG_H
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#define XZ_DEC_SINGLE
#define XZ_DEC_ARM
#define XZ_EXTERN extern
#include "xz.h"
#define GFP_KERNEL 0
#define kmalloc(size, flags) malloc(size)
#define kfree(p) free(p)
#define vmalloc(size) malloc(size)
#define vfree(p) free(p)
#define memeq(a, b, size) (memcmp(a, b, size) == 0)
#define memzero(buf, size) memset(buf, 0, size)
#define min(x, y) ((x) < (y) ? (x) : (y))
#define min_t(type, x, y) min((type)(x), (type)(y))
#define fallthrough __attribute__((__fallthrough__))
#ifndef __always_inline
#define __always_inline inline __attribute__((__always_inline__))
#endif
static inline uint32_t get_unaligned_le32(const void *p) { const uint8_t *b = p; return b[0] | b[1] << 8 | b[2] << 16 | (uint32_t)b[3] << 24; }
static inline uint32_t get_unaligned_be32(const void *p) { const uint8_t *b = p; return (uint32_t)b[0] << 24 | b[1] << 16 | b[2] << 8 | b[3]; }
static inline void put_unaligned_le32(uint32_t v, void *p) { uint8_t *b = p; b[0] = v; b[1] = v >> 8; b[2] = v >> 16; b[3] = v >> 24; }
static inline void put_unaligned_be32(uint32_t v, void *p) { uint8_t *b = p; b[3] = v; b[2] = v >> 8; b[1] = v >> 16; b[0] = v >> 24; }
#define get_le32 get_unaligned_le32
#endif
