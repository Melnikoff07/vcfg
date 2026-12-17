#include "plugin_common.h"
#include <Common.h>

// Thanks to OSM
// https://github.com/OSM-Made/PS4-Notify/blob/c6d259bc5bd4aa519f5b0ce4f5e27ef7cb01ffdd/Notify.cpp

// For pre formatted strings. Bounded copies (message / iconUri are 1024 bytes each), the request zeroed first.
// IO thread only (vnotify.c): the call goes to the system, never from the game's render / flip thread.
void NotifyStatic(const char* IconUri, const char* text) {
    static OrbisNotificationRequest Buffer;   // 3 KB: not on the caller's stack
    memset(&Buffer, 0, sizeof(Buffer));
    Buffer.type = NotificationRequest;
    Buffer.unk3 = 0;
    Buffer.useIconImageUri = 1;
    Buffer.targetId = -1;
    strncpy(Buffer.message, text ? text : "", sizeof(Buffer.message) - 1);
    strncpy(Buffer.iconUri, IconUri ? IconUri : "", sizeof(Buffer.iconUri) - 1);
    sceKernelSendNotificationRequest(0, &Buffer, sizeof(Buffer), 0);
}

// For formatted strings (bounded: vsnprintf)
void Notify(const char* IconUri, const char *FMT, ...) {
    char msg[1024];
    va_list args;
    va_start(args, FMT);
    vsnprintf(msg, sizeof(msg), FMT, args);
    va_end(args);
    NotifyStatic(IconUri, msg);
}
