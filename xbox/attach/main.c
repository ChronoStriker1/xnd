#include <hal/debug.h>
#include <hal/video.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include <xboxkrnl/xboxkrnl.h>

#define IOCTL_VIRTUAL_CDROM_ATTACH 0x1EE7CD01
#define IOCTL_VIRTUAL_CDROM_DETACH 0x1EE7CD02
#define MAX_SLICES 8

typedef struct {
    ULONG num_slices;
    ANSI_STRING slices[MAX_SLICES];
} attach_input_t;

static void pause_seconds(int seconds)
{
    LARGE_INTEGER delay = {.QuadPart = (LONGLONG)seconds * -10000000};
    KeDelayExecutionThread(KernelMode, FALSE, &delay);
}

static NTSTATUS virtual_cdrom_ioctl(ULONG code, void *input, ULONG input_length)
{
    ANSI_STRING name;
    RtlInitAnsiString(&name, "\\Device\\CdRom1");
    OBJECT_ATTRIBUTES attributes;
    InitializeObjectAttributes(&attributes, &name, OBJ_CASE_INSENSITIVE, NULL, NULL);
    HANDLE handle;
    IO_STATUS_BLOCK io;
    NTSTATUS status = NtOpenFile(&handle, GENERIC_READ | SYNCHRONIZE, &attributes, &io,
                                 FILE_SHARE_READ, FILE_SYNCHRONOUS_IO_NONALERT);
    if (!NT_SUCCESS(status)) {
        debugPrint("open \\Device\\CdRom1 failed: %08lx\n", status);
        return status;
    }
    status = NtDeviceIoControlFile(handle, NULL, NULL, NULL, &io, code, input, input_length, NULL, 0);
    NtClose(handle);
    return status;
}

static void launch_virtual_disc(void)
{
    if (!LaunchDataPage) {
        LaunchDataPage = MmAllocateContiguousMemory(0x1000);
    }
    MmPersistContiguousMemory(LaunchDataPage, 0x1000, TRUE);
    memset(LaunchDataPage, 0, 0x1000);
    LaunchDataPage->Header.dwLaunchDataType = 0xFFFFFFFF;
    LaunchDataPage->Header.dwTitleId = 0;
    strcpy(LaunchDataPage->Header.szLaunchPath, "\\Device\\CdRom0;default.xbe");
    HalReturnToFirmware(HalQuickRebootRoutine);
}

static char g_lines[MAX_SLICES][256];

int main(void)
{
    XVideoSetMode(640, 480, 32, REFRESH_DEFAULT);
    debugPrint("Netloader attach\n");

    FILE *config = fopen("D:\\attach.txt", "r");
    if (!config) {
        debugPrint("D:\\attach.txt not found\n");
        pause_seconds(15);
        HalReturnToFirmware(HalQuickRebootRoutine);
    }
    attach_input_t input = {0};
    bool detach = false, launch = false;
    char line[256];
    while (fgets(line, sizeof line, config)) {
        line[strcspn(line, "\r\n")] = 0;
        if (strcmp(line, "detach") == 0) {
            detach = true;
        } else if (strcmp(line, "launch") == 0) {
            launch = true;
        } else if (strncmp(line, "slice=", 6) == 0 && input.num_slices < MAX_SLICES) {
            strcpy(g_lines[input.num_slices], line + 6);
            RtlInitAnsiString(&input.slices[input.num_slices], g_lines[input.num_slices]);
            debugPrint("slice %lu: %s\n", input.num_slices, g_lines[input.num_slices]);
            input.num_slices++;
        }
    }
    fclose(config);

    NTSTATUS status;
    if (detach) {
        status = virtual_cdrom_ioctl(IOCTL_VIRTUAL_CDROM_DETACH, NULL, 0);
        debugPrint("detach: %08lx\n", status);
    } else {
        ULONG length = sizeof(ULONG) + input.num_slices * sizeof(ANSI_STRING);
        status = virtual_cdrom_ioctl(IOCTL_VIRTUAL_CDROM_ATTACH, &input, length);
        debugPrint("attach: %08lx\n", status);
    }

    if (NT_SUCCESS(status) && launch && !detach) {
        debugPrint("launching \\Device\\CdRom0\\default.xbe in 5 s\n");
        pause_seconds(5);
        launch_virtual_disc();
    }
    debugPrint("returning to the dashboard in 15 s\n");
    pause_seconds(15);
    HalReturnToFirmware(HalQuickRebootRoutine);
    return 0;
}
