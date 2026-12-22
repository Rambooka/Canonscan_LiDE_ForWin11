
/* --- added by build.sh for the Windows (Cygwin) build ---
   A 1 ms usleep() on Windows really sleeps one timer tick, about 15.6 ms.
   The read loop makes five such waits per 61 kB block, which caps it near
   770 kB/s. A full-width 1200 dpi colour scan produces more than that, the
   scanner's buffer overflows and it stops sending ("wait_for_data: timed
   out"). Wait the intended time by watching the clock instead. */
#ifdef __CYGWIN__
#include <time.h>
static void
short_wait_usec (long usec)
{
  struct timespec t0, t;
  if (usec <= 0)
    return;
  if (usec > 3000)
    {
      usleep (usec);
      return;
    }
  clock_gettime (CLOCK_MONOTONIC, &t0);
  do
    clock_gettime (CLOCK_MONOTONIC, &t);
  while ((t.tv_sec - t0.tv_sec) * 1000000L
	 + (t.tv_nsec - t0.tv_nsec) / 1000L < usec);
}
#define usleep(us) short_wait_usec ((long) (us))
#endif
/* --- end of addition --- */
