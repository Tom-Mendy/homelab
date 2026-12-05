FROM ghcr.io/cinnyapp/cinny:v4.12.8@sha256:e78446681ad5eb68c10dd7c38e2811ff86514c378d0568dcf9bb1a7aabf0cfde
RUN apk --no-cache upgrade \
    && sed -i '/^user[[:space:]]/d; s@/run/nginx.pid@/tmp/nginx.pid@' /etc/nginx/nginx.conf \
    && sed -i 's/:80;/:8080;/; s/listen 80;/listen 8080;/' /etc/nginx/conf.d/default.conf
USER 101:101
ENTRYPOINT ["nginx", "-g", "daemon off;"]
