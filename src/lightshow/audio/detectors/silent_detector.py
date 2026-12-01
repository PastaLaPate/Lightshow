from lightshow.audio.types import AudioData


class SilentDetector:
    def detect(self, data: AudioData):
        # Use mel energies for silence detection - more accurate across frequency spectrum
        return data.get_hz_mean(0, 1722.65625) < 2 * 1e5
