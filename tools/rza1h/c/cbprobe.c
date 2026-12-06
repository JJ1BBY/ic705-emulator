/* C-2.2-1 probe: cost of one C -> Python callback (ctypes CFUNCTYPE). No Unicorn. */
#include <stdint.h>
#define EXPORT __declspec(dllexport)
typedef uint32_t (*rd_fn)(uint32_t id);
typedef void (*wr_fn)(uint32_t id, uint32_t value);
EXPORT uint32_t cb_loop_read(rd_fn f, uint32_t n)
{
    uint32_t s = 0;
    for (uint32_t i = 0; i < n; i++) s += f(i & 7);
    return s;
}
EXPORT void cb_loop_write(wr_fn f, uint32_t n)
{
    for (uint32_t i = 0; i < n; i++) f(i & 7, i);
}
