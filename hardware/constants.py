"""
Hardware Constants

This file centralizes all magic numbers, timing values, and configuration strings
used throughout the hardware module. This follows the DRY (Don't Repeat Yourself)
principle and makes it easy to adjust hardware behavior in one place.

Why separate constants?
- Easy to tune timing without hunting through code
- Clear documentation of hardware behavior
- Type safety and IDE autocomplete
- Easy to test with different values
"""

from enum import Enum

from config.settings import (
    BUTTON_LONG_PRESS_DURATION,
    GPIO_BUTTON_PIN,
    GPIO_LED_GREEN,
    GPIO_LED_ORANGE,
    GPIO_LED_RED,
)

# =============================================================================
# GPIO PIN CONFIGURATION
# =============================================================================
# Import from central config.settings to maintain single source of truth
# NEVER modify here - change in config/settings.py instead!


# =============================================================================
# BUTTON TIMING CONSTANTS
# =============================================================================
# Button debouncing prevents false triggers from electrical noise
# when the button is pressed/released

# How long to ignore button signals after a press (in seconds)
# 50ms is standard for mechanical buttons - electrical bounce settles by then
BUTTON_DEBOUNCE_TIME = 0.05

# Long press duration (imported from config.settings)
# Hold button for this duration to trigger long press action
# Configured in config/settings.py: BUTTON_LONG_PRESS_DURATION


# =============================================================================
# LED STATUS PATTERNS
# =============================================================================
# Defines which LEDs should be on/off for each system state


class LEDColor(Enum):
    """Individual LED colors available"""

    GREEN = "green"
    ORANGE = "orange"
    RED = "red"


class LEDPattern(Enum):
    """
    System states mapped to LED patterns.
    Each pattern defines: (green, orange, red, should_blink, blink_color)
    """

    # All off during boot
    OFF = "off"

    # Green solid when ready
    READY = "ready"

    # Green blinking during recording
    RECORDING = "recording"

    # Orange solid while processing/uploading
    PROCESSING = "processing"

    # Red solid for errors
    ERROR = "error"


# Map each pattern to its LED states
# Format: (green_on, orange_on, red_on, should_blink, blink_color)
LED_PATTERN_CONFIG = {
    LEDPattern.OFF: (False, False, False, False, None),
    LEDPattern.READY: (True, False, False, False, None),
    LEDPattern.RECORDING: (False, False, False, True, LEDColor.GREEN),
    LEDPattern.PROCESSING: (False, True, False, False, None),
    LEDPattern.ERROR: (False, False, True, False, None),
}


# =============================================================================
# THREADING CONFIGURATION
# =============================================================================
# Thread behavior settings

# How long to wait for threads to stop gracefully before forcing (seconds)
THREAD_SHUTDOWN_TIMEOUT = 2.0

# Main loop update frequency (seconds)
# 10Hz provides responsive button handling without wasting CPU
MAIN_LOOP_INTERVAL = 0.1


# =============================================================================
# LOGGING CONFIGURATION
# =============================================================================
# Log level names for hardware components

LOG_LEVEL_DEBUG = "DEBUG"
LOG_LEVEL_INFO = "INFO"
LOG_LEVEL_WARNING = "WARNING"
LOG_LEVEL_ERROR = "ERROR"
