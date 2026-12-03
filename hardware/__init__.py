"""
Hardware Module

GPIO hardware abstraction for Raspberry Pi.

Provides automatic detection and graceful fallback between real hardware
and mock implementations for testing.

Public API:
    - HardwareFactory: Factory for creating hardware components
    - create_gpio: Quick GPIO creation with auto-detection
    - GPIOInterface: GPIO contract
    - LEDPattern: LED status patterns (READY, RECORDING, ...)
    - LEDController: LED status display controller
    - ButtonController: Button input controller

Usage:
    from hardware import create_gpio

    # Auto-detects real vs mock hardware
    gpio = create_gpio()

    # Or use high-level controllers
    from hardware import LEDController, ButtonController

    led = LEDController()
    button = ButtonController()
"""

from hardware.constants import LEDPattern
from hardware.controllers.button_controller import ButtonController
from hardware.controllers.led_controller import LEDController
from hardware.factory import HardwareFactory, create_gpio
from hardware.interfaces.gpio_interface import GPIOInterface

__all__ = [
    "ButtonController",
    "GPIOInterface",
    "HardwareFactory",
    "LEDController",
    "LEDPattern",
    "create_gpio",
]
