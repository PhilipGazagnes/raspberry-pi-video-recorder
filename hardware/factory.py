"""
Hardware Factory

Factory pattern for creating hardware implementations.
Automatically selects real or mock implementations based on availability.

Why use a factory?
1. Single place to decide real vs mock hardware
2. Easy to force mock mode for testing
3. Controllers don't need to know about implementation details
4. Follows "Open/Closed Principle" - easy to add new implementations

This is the "Factory Pattern" - a creational design pattern that provides
an interface for creating objects without specifying their concrete classes.
"""

import logging
from typing import Dict, Literal

from hardware.implementations.mock_gpio import MockGPIO
from hardware.implementations.rpi_gpio import RaspberryPiGPIO
from hardware.interfaces.gpio_interface import GPIOInterface

# Type aliases for better type hints
HardwareMode = Literal["auto", "real", "mock"]


class HardwareFactory:
    """
    Factory for creating hardware interface implementations.

    Usage:
        # Auto-detect (uses real hardware if available, mock otherwise)
        gpio = HardwareFactory.create_gpio()

        # Force mock mode (useful for testing)
        gpio = HardwareFactory.create_gpio(mode="mock")

        # Force real hardware (raises error if not available)
        gpio = HardwareFactory.create_gpio(mode="real")
    """

    _logger = logging.getLogger(__name__)

    @classmethod
    def create_gpio(
        cls,
        mode: HardwareMode = "auto",
    ) -> GPIOInterface:
        """
        Create a GPIO interface instance.

        Args:
            mode: "auto" (detect), "real" (force real hardware),
                  "mock" (force simulation)

        Returns:
            GPIOInterface implementation (RaspberryPiGPIO or MockGPIO)

        Raises:
            RuntimeError: If mode="real" but hardware not available

        Example:
            # Let factory decide based on availability
            gpio = HardwareFactory.create_gpio()

            # Force mock for testing
            gpio = HardwareFactory.create_gpio(mode="mock")
        """
        if mode == "mock":
            cls._logger.info("Creating Mock GPIO (forced)")
            return MockGPIO()

        if mode == "real":
            try:
                gpio = RaspberryPiGPIO()
                cls._logger.info("Creating Raspberry Pi GPIO (forced)")
                return gpio
            except Exception as e:
                raise RuntimeError(
                    f"Real GPIO requested but not available: {e}",
                ) from e

        # mode == "auto" - try real first, fall back to mock
        try:
            gpio = RaspberryPiGPIO()
            cls._logger.info("Creating Raspberry Pi GPIO (auto-detected)")
            return gpio
        except Exception as e:
            cls._logger.warning(
                f"Real GPIO not available ({e}), using Mock GPIO",
            )
            return MockGPIO()

    @classmethod
    def is_real_hardware_available(cls) -> Dict[str, bool]:
        """
        Check which real hardware is available.

        Useful for diagnostics and configuration display.

        Returns:
            Dictionary with availability status:
            {
                'gpio': True/False
            }

        Example:
            status = HardwareFactory.is_real_hardware_available()
            if not status['gpio']:
                print("Warning: Running in GPIO simulation mode")
        """
        status = {
            "gpio": False,
        }

        # Check GPIO
        try:
            gpio = RaspberryPiGPIO()
            status["gpio"] = gpio.is_available()
            gpio.cleanup()
        except Exception:
            pass

        return status


# Convenience functions for quick creation
# These are shortcuts for the most common usage patterns


def create_gpio(force_mock: bool = False) -> GPIOInterface:
    """
    Quick GPIO creation with simple mock override.

    Args:
        force_mock: If True, always use mock (good for testing)

    Returns:
        GPIO interface

    Example:
        # Normal usage
        gpio = create_gpio()

        # Testing
        gpio = create_gpio(force_mock=True)
    """
    mode = "mock" if force_mock else "auto"
    return HardwareFactory.create_gpio(mode=mode)
