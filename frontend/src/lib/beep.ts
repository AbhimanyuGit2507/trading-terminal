/** Three short tones. Silent where the browser does not allow sound. */
export function beep(): void {
  try {
    const audio = new AudioContext();
    for (const start of [0, 0.25, 0.5]) {
      const tone = audio.createOscillator();
      const volume = audio.createGain();
      tone.frequency.value = 880;
      volume.gain.value = 0.15;
      tone.connect(volume).connect(audio.destination);
      tone.start(audio.currentTime + start);
      tone.stop(audio.currentTime + start + 0.15);
    }
    setTimeout(() => void audio.close(), 1200);
  } catch {
    // The message is on the screen.
  }
}
