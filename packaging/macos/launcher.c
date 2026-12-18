/* OpenDive.app's main executable.
 *
 * It starts the Python that ships inside the bundle (Contents/Resources/python, from
 * python-build-standalone) in this same process and runs `opendive.app`. Running Python in-process,
 * not exec'ing a python binary, keeps the app's own code signature and Info.plist in charge, so
 * macOS asks for Microphone, Accessibility, Screen Recording and Automation on behalf of "OpenDive"
 * and remembers the answers for the app.
 *
 * Layout it expects (packaging/macos/build.sh makes it):
 *   Contents/MacOS/OpenDive                  this program
 *   Contents/Resources/python/               PYTHONHOME (bin/python3.X, lib/libpython3.X.dylib, lib/python3.X/)
 *   Contents/Resources/app/                  the fastcu and opendive packages (on sys.path through
 *                                            site-packages/opendive-app.pth, so the bundled python3.X
 *                                            finds them too: `.../python/bin/python3.12 -m opendive`)
 *
 * Built with: clang -O2 -arch arm64 -mmacosx-version-min=14.0 launcher.c -I<home>/include/python3.X
 *             -L<home>/lib -lpython3.X -Wl,-rpath,@executable_path/../Resources/python/lib
 * On Linux the same file builds for the packaging tests (the executable path comes from /proc).
 */
#include <Python.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#ifdef __APPLE__
#include <mach-o/dyld.h>
#endif

#ifndef OPENDIVE_MODULE
#define OPENDIVE_MODULE "opendive.app"
#endif

static int executable_path(char *out, size_t n) {
    char raw[PATH_MAX];
#ifdef __APPLE__
    uint32_t size = sizeof(raw);
    if (_NSGetExecutablePath(raw, &size) != 0) return -1;
#else
    ssize_t len = readlink("/proc/self/exe", raw, sizeof(raw) - 1);
    if (len < 0) return -1;
    raw[len] = '\0';
#endif
    if (realpath(raw, out) == NULL) return -1;
    (void)n;
    return 0;
}

/* dirname in place, n times: ".../Contents/MacOS/OpenDive" -> ".../Contents" for n = 2 */
static void up(char *path, int n) {
    for (int i = 0; i < n; i++) {
        char *slash = strrchr(path, '/');
        if (slash == NULL || slash == path) { path[1] = '\0'; return; }
        *slash = '\0';
    }
}

static int fail(PyConfig *config, PyStatus status) {
    PyConfig_Clear(config);
    if (PyStatus_IsExit(status)) return status.exitcode;
    fprintf(stderr, "OpenDive: cannot start Python: %s\n", status.err_msg ? status.err_msg : "unknown error");
    return 70;
}

int main(int argc, char **argv) {
    char exe[PATH_MAX], contents[PATH_MAX], home[PATH_MAX + 64], python[PATH_MAX + 96];
    if (executable_path(exe, sizeof(exe)) != 0) {
        fprintf(stderr, "OpenDive: cannot find its own executable\n");
        return 70;
    }
    snprintf(contents, sizeof(contents), "%s", exe);
    up(contents, 2);
    snprintf(home, sizeof(home), "%s/Resources/python", contents);
    snprintf(python, sizeof(python), "%s/bin/python%d.%d", home, PY_MAJOR_VERSION, PY_MINOR_VERSION);

    PyConfig config;
    PyConfig_InitPythonConfig(&config);
    config.use_environment = 0;        /* a PYTHONHOME / PYTHONPATH from the user's shell must not leak in */
    config.user_site_directory = 0;    /* nor ~/.local packages */
    config.write_bytecode = 0;         /* the bundle is signed: nothing may be written inside it */
    config.parse_argv = 0;             /* the app's arguments are OpenDive's, not Python's */
    config.safe_path = 1;
    config.site_import = 1;

    PyStatus status;
    if (PyStatus_Exception(status = PyConfig_SetBytesString(&config, &config.home, home))) return fail(&config, status);
    if (PyStatus_Exception(status = PyConfig_SetBytesString(&config, &config.executable, python))) return fail(&config, status);
    if (PyStatus_Exception(status = PyConfig_SetBytesString(&config, &config.program_name, python))) return fail(&config, status);
    if (PyStatus_Exception(status = PyConfig_SetBytesString(&config, &config.run_module, OPENDIVE_MODULE))) return fail(&config, status);

    /* sys.argv: the module path (set by runpy), then the arguments without the old "-psn_..." from Launch Services */
    char **args = calloc((size_t)argc + 1, sizeof(char *));
    if (args == NULL) return 70;
    int n = 0;
    args[n++] = argv[0];
    for (int i = 1; i < argc; i++)
        if (strncmp(argv[i], "-psn_", 5) != 0) args[n++] = argv[i];
    status = PyConfig_SetBytesArgv(&config, n, args);
    free(args);
    if (PyStatus_Exception(status)) return fail(&config, status);

    status = Py_InitializeFromConfig(&config);
    if (PyStatus_Exception(status)) return fail(&config, status);
    PyConfig_Clear(&config);
    return Py_RunMain();
}
