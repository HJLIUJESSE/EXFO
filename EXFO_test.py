import socket
import argparse
import signal
import time


LASER_IP = "169.254.230.22"
LASER_PORT = 5025

# Default laser settings. Command-line options override these values.
DEFAULT_WAVELENGTH_NM: float | None = 1550.0
DEFAULT_POWER_DBM: float | None = None
DEFAULT_OUTPUT: bool | None = None
DEFAULT_SWEEP_START_NM = 1500.0
DEFAULT_SWEEP_STOP_NM = 1600.0
DEFAULT_SWEEP_SPEED_NM_PER_S = 10.0
SWEEP_OVERSHOOT_NM = 2.0

# Software guard rails. Adjust these to match the installed T500S option.
MIN_WAVELENGTH_NM = 1240.0
MAX_WAVELENGTH_NM = 1680.0
MIN_POWER_DBM = 0.0
MAX_POWER_DBM = 13.0
POWER_RANGE_NOTE = (
    "This T500S model reports 10 dBm now. EXFO lists 10 dBm nominal output "
    "power and 13/14 dBm maximum output power for T500S variants."
)


class ExfoT500S:
    def __init__(
        self,
        host: str,
        port: int = 5025,
        timeout: float = 10.0,
    ) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.sock: socket.socket | None = None

    def connect(self) -> None:
        self.sock = socket.create_connection(
            (self.host, self.port),
            timeout=self.timeout,
        )
        self.sock.settimeout(self.timeout)

    def close(self) -> None:
        if self.sock is not None:
            self.sock.close()
            self.sock = None

    def write(self, command: str) -> None:
        if self.sock is None:
            raise RuntimeError("Laser is not connected")

        message = command.rstrip("\r\n") + "\n"
        self.sock.sendall(message.encode("latin-1"))

    def query(self, command: str) -> str:
        if self.sock is None:
            raise RuntimeError("Laser is not connected")

        self.write(command)

        data = bytearray()
        while not data.endswith(b"\n"):
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError(
                    "Connection closed before receiving full response"
                )
            data.extend(chunk)

        return data.decode("latin-1").strip()

    def check_error(self) -> str:
        return self.query("SYST:ERR:NEXT?")

    def assert_no_error(self, action: str) -> None:
        error = self.check_error()
        if not error.startswith("0"):
            raise RuntimeError(f"{action} failed: {error}")

    def clear_errors(self) -> None:
        for _ in range(20):
            error = self.check_error()
            if error.startswith("0"):
                return
        raise RuntimeError("Could not clear instrument error queue")

    def set_wavelength_nm(self, wavelength_nm: float) -> None:
        if not MIN_WAVELENGTH_NM <= wavelength_nm <= MAX_WAVELENGTH_NM:
            raise ValueError(
                f"wavelength must be between {MIN_WAVELENGTH_NM} and "
                f"{MAX_WAVELENGTH_NM} nm"
            )

        self.clear_errors()
        self.write(f"SOUR:WAV {wavelength_nm:.3f}NM")
        self.assert_no_error("Set wavelength")

    def get_wavelength(self) -> str:
        return self.query("SOUR:WAV?")

    def get_wavelength_nm(self) -> float:
        return float(self.get_wavelength()) * 1e9

    def set_power_dbm(self, power_dbm: float) -> None:
        if not MIN_POWER_DBM <= power_dbm <= MAX_POWER_DBM:
            raise ValueError(
                f"power must be between {MIN_POWER_DBM} and {MAX_POWER_DBM} dBm"
            )

        self.clear_errors()
        self.write(f"SOUR:POW {power_dbm:.3f}")
        try:
            self.assert_no_error("Set power")
        except RuntimeError as exc:
            raise RuntimeError(
                f"{exc}\nRequested power was {power_dbm:.3f} dBm. "
                f"{POWER_RANGE_NOTE}"
            ) from exc

    def get_power(self) -> str:
        return self.query("SOUR:POW?")

    def get_power_dbm(self) -> float:
        return float(self.get_power())

    def set_output(self, enabled: bool) -> None:
        target = "1" if enabled else "0"
        command = f"OUTP:STAT {'ON' if enabled else 'OFF'}"
        deadline = time.monotonic() + 15.0
        last_error = ""

        while time.monotonic() < deadline:
            self.clear_errors()
            self.write(command)
            error = self.check_error()
            if error.startswith("0"):
                for _ in range(30):
                    if self.get_output().strip() == target:
                        return
                    time.sleep(0.2)
                last_error = f"output state did not reach {target}"
            else:
                last_error = error
                time.sleep(0.5)

        raise RuntimeError(f"Set output failed: {last_error}")

    def get_output(self) -> str:
        return self.query("OUTP?")

    def set_sweep_start_nm(self, wavelength_nm: float) -> None:
        self.clear_errors()
        self.write(f"SOUR:WAV:SWE:START {wavelength_nm:.3f}NM")
        self.assert_no_error("Set sweep start")

    def get_sweep_start_nm(self) -> float:
        return float(self.query("SOUR:WAV:SWE:START?")) * 1e9

    def set_sweep_stop_nm(self, wavelength_nm: float) -> None:
        self.clear_errors()
        self.write(f"SOUR:WAV:SWE:STOP {wavelength_nm:.3f}NM")
        self.assert_no_error("Set sweep stop")

    def get_sweep_stop_nm(self) -> float:
        return float(self.query("SOUR:WAV:SWE:STOP?")) * 1e9

    def set_sweep_speed_nm_per_s(self, speed_nm_per_s: float) -> None:
        speed_m_per_s = speed_nm_per_s * 1e-9
        self.clear_errors()
        self.write(f"SOUR:WAV:SWE:SPE {speed_m_per_s:.9E}")
        self.assert_no_error("Set sweep speed")

    def get_sweep_speed_nm_per_s(self) -> float:
        return float(self.query("SOUR:WAV:SWE:SPE?")) * 1e9

    def get_sweep_time_s(self) -> float:
        return float(self.query("SOUR:WAV:SWE:TIME?"))

    def stop_sweep(self) -> None:
        for command in ("ABOR", "ABORT", "SOUR:WAV:SWE:STAT STOP"):
            self.clear_errors()
            self.write(command)
            error = self.check_error()
            if error.startswith("0"):
                return

        print("Warning: stop sweep command was not accepted; continuing setup.")

    def start_sweep(self) -> None:
        deadline = time.monotonic() + 30.0
        errors = []

        while time.monotonic() < deadline:
            errors = []
            for command in ("INIT", "INIT:IMM", "SOUR:WAV:SWE:STAT START"):
                self.clear_errors()
                self.write(command)
                error = self.check_error()
                if error.startswith("0"):
                    print(f"Start sweep command: {command}")
                    return
                errors.append(f"{command}: {error}")

                if "BusyException" in error:
                    break

            time.sleep(1.0)

        raise RuntimeError("Start sweep failed. Tried " + " | ".join(errors))

    def try_write(self, command: str, description: str) -> bool:
        self.clear_errors()
        self.write(command)
        error = self.check_error()
        if error.startswith("0"):
            return True

        print(f"Warning: {description} skipped: {error}")
        return False

    def configure_sweep(
        self,
        start_nm: float,
        stop_nm: float,
        speed_nm_per_s: float,
    ) -> float:
        if start_nm >= stop_nm:
            raise ValueError("sweep start must be lower than sweep stop")
        if not MIN_WAVELENGTH_NM <= start_nm <= MAX_WAVELENGTH_NM:
            raise ValueError(f"sweep start is outside {MIN_WAVELENGTH_NM}-{MAX_WAVELENGTH_NM} nm")
        if not MIN_WAVELENGTH_NM <= stop_nm <= MAX_WAVELENGTH_NM:
            raise ValueError(f"sweep stop is outside {MIN_WAVELENGTH_NM}-{MAX_WAVELENGTH_NM} nm")
        if speed_nm_per_s <= 0:
            raise ValueError("sweep speed must be positive")

        self.stop_sweep()
        self.set_sweep_start_nm(start_nm)
        self.set_sweep_stop_nm(stop_nm)
        self.set_sweep_speed_nm_per_s(speed_nm_per_s)

        return abs(stop_nm - start_nm) / speed_nm_per_s

    def run_sweep(
        self,
        start_nm: float,
        stop_nm: float,
        speed_nm_per_s: float,
    ) -> None:
        instrument_stop_nm = min(stop_nm + SWEEP_OVERSHOOT_NM, MAX_WAVELENGTH_NM)
        sweep_time_s = self.configure_sweep(start_nm, instrument_stop_nm, speed_nm_per_s)

        print(f"Sweep start: {self.get_sweep_start_nm():.3f} nm")
        print(f"Target stop: {stop_nm:.3f} nm")
        print(f"Instrument sweep stop: {self.get_sweep_stop_nm():.3f} nm")
        print(f"Sweep speed: {self.get_sweep_speed_nm_per_s():.3f} nm/s")
        print(f"Sweep one-way time: {sweep_time_s:.3f} s")

        self.set_wavelength_nm(start_nm)
        print(f"Preset wavelength: {self.get_wavelength_nm():.3f} nm")

        self.set_output(True)
        print("Laser output:", self.get_output())
        time.sleep(2.0)

        self.start_sweep()
        print("Sweep started")

        reached_stop = False
        last_print_time = 0.0
        deadline = time.monotonic() + (2.0 * sweep_time_s) + 15.0
        while time.monotonic() < deadline:
            time.sleep(0.1)
            wavelength_nm = self.get_wavelength_nm()
            now = time.monotonic()
            if now - last_print_time >= 1.0 or wavelength_nm >= stop_nm:
                operation_status = self.query("STAT:OPER:COND?")
                print(f"Sweeping: {wavelength_nm:.3f} nm, operation status {operation_status}")
                last_print_time = now
            else:
                operation_status = ""

            if wavelength_nm >= stop_nm:
                reached_stop = True
                print(f"Sweep reached target wavelength: {wavelength_nm:.3f} nm")
                self.set_output(False)
                print("Laser output:", self.get_output())
                break

            if not operation_status:
                operation_status = self.query("STAT:OPER:COND?")
            if operation_status.strip() == "0":
                break

        if not reached_stop:
            print(
                f"Warning: sweep stopped before reaching {stop_nm:.3f} nm. "
                f"Last wavelength: {self.get_wavelength_nm():.3f} nm"
            )

        print(f"Final wavelength: {self.get_wavelength_nm():.3f} nm")

    def __enter__(self) -> "ExfoT500S":
        self.connect()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()


class OutputShutdownGuard:
    def __init__(self, laser: ExfoT500S) -> None:
        self.laser = laser
        self.armed = False
        self.done = False

    def arm(self) -> None:
        self.armed = True

    def disarm(self) -> None:
        self.armed = False

    def shutdown(self, reason: str, force: bool = False) -> None:
        if self.done or (not self.armed and not force):
            return

        self.done = True
        print(f"Shutdown protection: {reason}; turning laser output OFF.")
        try:
            self.laser.set_output(False)
        except Exception as exc:
            print(f"Warning: failed to turn laser output OFF: {exc}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Control EXFO T500S wavelength, output power, and laser output."
    )
    parser.add_argument("--host", default=LASER_IP, help="Laser IP address")
    parser.add_argument("--port", type=int, default=LASER_PORT, help="SCPI TCP port")
    parser.add_argument(
        "--wavelength-nm",
        type=float,
        default=DEFAULT_WAVELENGTH_NM,
        help="Target wavelength in nm",
    )
    parser.add_argument(
        "--power-dbm",
        type=float,
        default=DEFAULT_POWER_DBM,
        help="Target output power in dBm. Omit to keep the current power.",
    )
    parser.add_argument(
        "--output",
        choices=("on", "off", "keep"),
        default=(
            "keep"
            if DEFAULT_OUTPUT is None
            else "on"
            if DEFAULT_OUTPUT
            else "off"
        ),
        help="Laser output state after setting wavelength and power",
    )
    parser.add_argument(
        "--safe-exit-off",
        action="store_true",
        help="Turn output OFF before a normal program exit",
    )
    parser.add_argument(
        "--single",
        action="store_true",
        help="Use single wavelength/power/output settings instead of sweep flow.",
    )
    parser.add_argument(
        "--sweep-start-nm",
        type=float,
        default=DEFAULT_SWEEP_START_NM,
        help="Sweep start wavelength in nm",
    )
    parser.add_argument(
        "--sweep-stop-nm",
        type=float,
        default=DEFAULT_SWEEP_STOP_NM,
        help="Sweep stop wavelength in nm",
    )
    parser.add_argument(
        "--sweep-speed-nm-s",
        type=float,
        default=DEFAULT_SWEEP_SPEED_NM_PER_S,
        help="Sweep speed in nm/s",
    )
    return parser.parse_args()


def install_signal_handlers(guard: OutputShutdownGuard) -> None:
    def handle_signal(signum, _frame) -> None:
        guard.shutdown(f"received signal {signum}", force=True)
        raise SystemExit(128 + signum)

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), handle_signal)


if __name__ == "__main__":
    args = parse_args()

    with ExfoT500S(args.host, args.port) as laser:
        guard = OutputShutdownGuard(laser)
        install_signal_handlers(guard)

        identity = laser.query("*IDN?")
        print("Instrument:", identity)

        try:
            print(f"Initial wavelength: {laser.get_wavelength_nm():.3f} nm")
            print(f"Initial power: {laser.get_power_dbm():.3f} dBm")
            print("Initial output:", laser.get_output())

            if args.single:
                if args.wavelength_nm is not None:
                    laser.set_wavelength_nm(args.wavelength_nm)
                    print(f"Set wavelength: {laser.get_wavelength_nm():.3f} nm")

                if args.power_dbm is not None:
                    laser.set_power_dbm(args.power_dbm)
                    print(f"Set power: {laser.get_power_dbm():.3f} dBm")

                if args.output != "keep":
                    output_enabled = args.output == "on"
                    if output_enabled:
                        guard.arm()
                    laser.set_output(output_enabled)
                    print("Set output:", laser.get_output())
                    guard.disarm()
            else:
                guard.arm()
                laser.run_sweep(
                    args.sweep_start_nm,
                    args.sweep_stop_nm,
                    args.sweep_speed_nm_s,
                )

            operation_status = laser.query("STAT:OPER:COND?")
            print("Operation status:", operation_status)

            error = laser.check_error()
            print("Error:", error)
        except Exception:
            guard.shutdown("program failed")
            raise
        finally:
            if args.safe_exit_off or not args.single:
                try:
                    laser.set_output(False)
                    print("Safe exit output:", laser.get_output())
                except Exception as exc:
                    print(f"Warning: failed to turn laser output OFF: {exc}")
