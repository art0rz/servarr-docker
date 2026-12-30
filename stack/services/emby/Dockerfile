FROM emby/embyserver:latest
# Fail the build if the upstream FFmpeg path changes.
RUN test -x /bin/ffmpeg && mv /bin/ffmpeg /bin/ffmpeg.real
COPY ffmpeg /bin/ffmpeg
COPY start /bin/servarr-start
ENTRYPOINT ["/bin/servarr-start"]
