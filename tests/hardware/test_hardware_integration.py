"""
Hardware Module Integration Tests

Focused tests following CLAUDE.md: simplicity first, top priorities only.

Tests cover:
1. Mock implementations work correctly
2. Controllers can be instantiated with mocks
3. Basic operations don't crash
4. Factory creates correct implementations
"""

import time

import pytest

# Import controllers
from hardware.controllers.button_controller import ButtonController
from hardware.controllers.led_controller import LEDController, LEDPattern

# Import factory
from hardware.factory import HardwareFactory

# Import implementations
from hardware.implementations.mock_gpio import MockGPIO

# Import GPIO enums
from hardware.interfaces.gpio_interface import PinState, PullMode


class TestMockImplementations:
    """Test mock implementations work correctly"""

    def test_mock_gpio_operations(self):
        """MockGPIO supports basic GPIO operations"""
        gpio = MockGPIO()

        # Setup and write
        gpio.setup_input(18, pull_mode=PullMode.UP)
        gpio.setup_output(12)
        gpio.write(12, PinState.HIGH)

        # Read
        value = gpio.read(18)
        assert value in [PinState.HIGH, PinState.LOW]

        gpio.cleanup()


class TestButtonController:
    """Test button controller basics"""

    def test_button_initialization(self):
        """Button controller initializes correctly"""
        gpio = MockGPIO()
        button = ButtonController(gpio=gpio, pin=18)

        assert button.pin == 18
        assert button.gpio == gpio

        button.cleanup()

    def test_button_with_callback(self):
        """Button can register callbacks"""
        gpio = MockGPIO()
        button = ButtonController(gpio=gpio, pin=18)

        callback_called = False

        def callback(press_type):
            nonlocal callback_called
            callback_called = True

        # Register callback using the correct method
        button.register_callback(callback)

        # Simulate press
        gpio.simulate_button_press(18)
        time.sleep(0.6)  # Wait for double-tap window + buffer

        assert callback_called
        button.cleanup()


class TestLEDController:
    """Test LED controller basics"""

    def test_led_initialization(self):
        """LED controller initializes correctly"""
        gpio = MockGPIO()
        led = LEDController(gpio=gpio)

        assert led.gpio == gpio

        led.cleanup()

    def test_led_set_status(self):
        """LED controller can set status patterns"""
        gpio = MockGPIO()
        led = LEDController(gpio=gpio)

        # Test setting patterns (should not crash)
        led.set_status(LEDPattern.OFF)
        led.set_status(LEDPattern.READY)
        led.set_status(LEDPattern.RECORDING)
        led.set_status(LEDPattern.PROCESSING)
        led.set_status(LEDPattern.ERROR)

        led.cleanup()


class TestHardwareFactory:
    """Test hardware factory"""

    def test_factory_creates_gpio_mock(self):
        """Factory creates mock GPIO"""
        gpio = HardwareFactory.create_gpio(mode="mock")

        assert isinstance(gpio, MockGPIO)
        gpio.cleanup()


class TestIntegration:
    """Integration tests"""

    def test_button_triggers_callback(self):
        """Button press can trigger action"""
        gpio = MockGPIO()
        button = ButtonController(gpio=gpio, pin=18)

        action_performed = False

        def on_press(press_type):
            nonlocal action_performed
            action_performed = True

        # Use the correct registration method
        button.register_callback(on_press)

        # Simulate press
        gpio.simulate_button_press(18)
        time.sleep(0.6)  # Wait for double-tap window + buffer

        assert action_performed
        button.cleanup()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
