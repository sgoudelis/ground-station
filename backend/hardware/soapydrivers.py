"""USB-capable SoapySDR factories, shared without importing native bindings."""

from enum import Enum


class SoapySDRDriverType(Enum):
    RTLSDR = "rtlsdr"
    HACKRF = "hackrf"
    AIRSPY = "airspy"
    AIRSPYHF = "airspyhf"
    BLADERF = "bladerf"
    SDRPLAY = "sdrplay"
    LIME = "lime"
    HYDRASDR = "hydrasdr"
    PLUTOSDR = "plutosdr"
    UHD = "uhd"
    SOAPYMIRI = "soapyMiri"
    UNKNOWN = "unknown"
