import ctypes
import queue
import threading
import numpy as np

# 1. Load the shared library (adjust path for Windows 'ngspice.dll' or macOS 'libngspice.dylib')
ngspice = ctypes.CDLL("libngspice.so")

# Thread-safe queues for streaming I/Q in and demodulated audio out
iq_in_queue = queue.Queue(maxsize=100)
audio_out_queue = queue.Queue()

# --- C STRUCTURES & CALLBACK TYPES ---
class vecvalues(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_char_p),
        ("creal", ctypes.c_double),
        ("cimag", ctypes.c_double),
        ("is_scale", ctypes.c_bool),
        ("is_complex", ctypes.c_bool),
    ]

class vecvaluesall(ctypes.Structure):
    _fields_ = [
        ("veccount", ctypes.c_int),
        ("vecindex", ctypes.c_int),
        ("vecsa", ctypes.POINTER(ctypes.POINTER(vecvalues))),
    ]

SEND_CHAR = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p)
SEND_STAT = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p)
CONTROL_EXIT = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int, ctypes.c_bool, ctypes.c_bool, ctypes.c_int, ctypes.c_void_p)
SEND_DATA = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.POINTER(vecvaluesall), ctypes.c_int, ctypes.c_int, ctypes.c_void_p)
SEND_INIT_DATA = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p)
BG_THREAD_RUNNING = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_bool, ctypes.c_int, ctypes.c_void_p)
GET_VSRC_DATA = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.POINTER(ctypes.c_double), ctypes.c_double, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p)

# --- STREAMING STATE & CALLBACKS ---
current_sample = 0j
last_step_idx = -1
FS_SPICE = 48_000.0

@GET_VSRC_DATA
def get_vsrc_data(voltage_ptr, time_sec, node_name, ident, userdata):
    global current_sample, last_step_idx
    
    # Advance to the next complex I/Q sample when simulation time crosses a sample boundary
    step_idx = int(time_sec * FS_SPICE)
    if step_idx > last_step_idx:
        # Blocks cleanly until SpyServer pushes the next I/Q sample
        current_sample = iq_in_queue.get()
        last_step_idx = step_idx

    name = node_name.decode("utf-8").lower()
    if name == "vi":
        voltage_ptr[0] = float(np.real(current_sample))
    elif name == "vq":
        voltage_ptr[0] = float(np.imag(current_sample))
    return 0

@SEND_DATA
def send_data(vecvaluesall_ptr, count, ident, userdata):
    # Extract the demodulated output node voltage at every simulation step
    v_all = vecvaluesall_ptr.contents
    for i in range(v_all.veccount):
        vec = v_all.vecsa[i].contents
        if vec.name == b"v(am_audio)":
            audio_out_queue.put(vec.creal)
    return 0

# Dummy callbacks required by ngSpice_Init
@SEND_CHAR
def send_char(msg, ident, userdata): return 0
@SEND_STAT
def send_stat(msg, ident, userdata): return 0
@CONTROL_EXIT
def control_exit(status, immediate, exit_upon_quit, ident, userdata): return 0
@SEND_INIT_DATA
def send_init_data(initdata, ident, userdata): return 0
@BG_THREAD_RUNNING
def bg_thread_running(running, ident, userdata): return 0

# 2. Initialize ngspice and register the external voltage callback
ngspice.ngSpice_Init(send_char, send_stat, control_exit, send_data, send_init_data, bg_thread_running, None)
ngspice.ngSpice_Init_Sync(get_vsrc_data, None, None, None, None)

# 3. Load netlist using 'external' voltage sources for Vi and Vq
netlist = [
    b"* Continuous Streaming SPICE Demodulator",
    b"Vi i_in 0 dc 0 external",
    b"Vq q_in 0 dc 0 external",
    b"Vlo_i lo_i 0 SIN(0 1 10k 0 0 90)",
    b"Vlo_q lo_q 0 SIN(0 1 10k 0 0 0)",
    b"B_rf rf_if 0 V = V(i_in)*V(lo_i) - V(q_in)*V(lo_q)",
    b"D1 rf_if am_raw D1N4148",
    b"R_load am_raw 0 10k",
    b"C_env am_raw 0 10n",
    b"C_dc am_raw am_audio 1u",
    b"R_dc am_audio 0 100k",
    b".model D1N4148 D(Is=2.52n Rs=0.568 N=1.752 Cjo=4p M=0.4 tt=20n)",
    b".tran 20.8333u 3600 uic",  # Run continuously for 1 hour (3600s)
    b".end",
    None
]

c_netlist = (ctypes.c_char_p * len(netlist))(*netlist)
ngspice.ngSpice_Circ(c_netlist)

# 4. Start simulation in background thread
ngspice.ngSpice_Command(b"bg_run")
