import numpy as np


class AudioData:
    """
    Audio data containing frequency spectrum (FFT) with X frequency elements.
    """

    def __init__(self, frequencies, sample_rate: int = 44100, chunk_size: int = 1024):
        """
        :param frequencies: Array of X frequency magnitude values from FFT
        """
        self.frequencies = frequencies
        self.sample_rate = sample_rate
        self.chunk_size = chunk_size

    def get_hz_mean(self, low: float, high: float) -> float:
        """Mean power in a frequency band, including at least one FFT bin."""
        start = min(
            int(low * self.chunk_size / self.sample_rate), len(self.frequencies) - 1
        )
        stop = min(
            max(start + 1, round(high * self.chunk_size / self.sample_rate)),
            len(self.frequencies),
        )
        return float(np.mean(self.frequencies[start:stop]))

    def get_freq_mean(self, range) -> float:
        """Get mean frequency magnitude over a range of indices."""
        if len(range) > 2:
            raise ValueError("Range must be a list of two elements.")
        return np.mean(self.frequencies[range[0] : range[1]])

    # Aliases for backwards compatibility with existing detectors
    def get_ps_mean(self, range):
        """Alias for get_freq_mean (power spectrum mean)."""
        return self.get_freq_mean(range)

    def get_mel_mean(self, range):
        """Alias for get_freq_mean (mel energies are now represented by frequencies)."""
        return self.get_freq_mean(range)
