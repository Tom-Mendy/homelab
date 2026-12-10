FROM docker.io/infisical/infisical:v0.167.23@sha256:5d6342838a2ffecc433d6c78c86ea7ca62ff0dab8d2fa26333bceee7ddaa5ad6
USER root
RUN npm pkg set overrides.cross-spawn=7.1.0 overrides.websocket-driver=0.8.0 dependencies.mongodb=7.8.0 \
 && npm install --omit=dev --ignore-scripts --no-audit --no-fund \
 && npm ls --omit=dev cross-spawn websocket-driver mongodb \
 && node -e 'const {MongoClient}=require("mongodb"); new MongoClient("mongodb://localhost:27017"); require("websocket-driver"); require("cross-spawn");' \
 && npm cache clean --force
USER 1001
