"""
Camry fork: footage page (param ForkFootagePage).

A small web page served by the comma itself on the local network (port 5050) while parked in Park (or with the car off).
From a phone or computer on the same Wi-Fi or hotspot it lists the drives on the device, plays them,
downloads any stretch of a drive as one MP4, keeps clips safe from the space cleaner, and deletes drives.

Everything runs on the device with the Python standard library: the comma has no ffmpeg program, so the
videos are re-wrapped (not re-encoded) into MP4 by the small muxer in this package. That costs almost no
CPU: the page only copies bytes from the recorded files in a different order.
"""
