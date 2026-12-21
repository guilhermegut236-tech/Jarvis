"""Camada de voz: microfone (16 kHz PCM), alto-falante (24 kHz PCM), VAD, STT e TTS."""
from .audio_io import AudioPlayer, MicStream, find_device, list_audio_devices

__all__ = ["AudioPlayer", "MicStream", "find_device", "list_audio_devices"]
