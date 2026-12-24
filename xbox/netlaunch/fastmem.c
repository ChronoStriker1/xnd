#include <stddef.h>

void *memcpy(void *restrict dst, const void *restrict src, size_t n)
{
    void *d = dst;
    size_t words = n >> 2;
    __asm__ volatile("pushfl; cld; rep movsl; movl %3, %%ecx; rep movsb; popfl"
                     : "+&D"(d), "+&S"(src), "+&c"(words)
                     : "r"(n & 3)
                     : "memory", "cc");
    return dst;
}

void *memset(void *dst, int c, size_t n)
{
    void *d = dst;
    size_t words = n >> 2;
    __asm__ volatile("pushfl; cld; rep stosl; movl %3, %%ecx; rep stosb; popfl"
                     : "+&D"(d), "+&c"(words)
                     : "a"((c & 0xFF) * 0x01010101u), "r"(n & 3)
                     : "memory", "cc");
    return dst;
}
