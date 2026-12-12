// DISCOM Grid Intelligence Platform + Simulator — Jenkins declarative pipeline.
//
//   Git push -> validate -> build 4 images -> start a throw-away CI stack and smoke-test it -> (registry mode) push images
//   -> (production) manual approval -> upload release over SSH -> deploy.sh on the Linux server
//      (backup, switch release, pull/build, wait for every health check, smoke test, AUTOMATIC ROLLBACK on any failure).
//
// Full setup (plugins, credentials, server preparation, rollback, restore): docs/JENKINS_DEPLOYMENT.md
//
// STATUS: written on a Windows machine without Jenkins or Docker — it has NOT been executed. The pieces it calls were checked
// separately: deploy/ci/smoke.py passed 7/7 against the running local stack; the shell scripts were syntax-checked; the compose
// file passed a static check. Expect to adjust labels / credential ids on the first run (docs/JENKINS_DEPLOYMENT.md §9).
//
// Agent requirements: Linux, label 'docker', docker CLI + compose v2 (>= 2.20), git, bash, python3 (+ venv for the optional E2E).
// Jenkins plugins: Pipeline, Git, Credentials Binding, SSH Agent, Timestamper. (No Docker Pipeline plugin needed: plain `docker` CLI.)
//
// Configuration comes from Jenkins "Global properties -> Environment variables" (or folder/job env), all optional:
//   REGISTRY_PREFIX       e.g. registry.example.com/discom  -> enables 'pull' mode (images pushed there). Empty -> 'build' mode.
//   DEPLOY_HOST_STAGING / DEPLOY_HOST_PRODUCTION   host names of the Linux servers
//   DEPLOY_USER (default deploy)   DEPLOY_DIR (default /opt/discom)
//   SSH_CREDENTIALS_STAGING (default discom-deploy-staging)  SSH_CREDENTIALS_PRODUCTION (default discom-deploy-production)
//   REGISTRY_CREDENTIALS_ID (default discom-registry)        PROD_APPROVERS (comma list of users/groups allowed to approve)
//   VITE_TILE_URL (map tiles baked into the UI image)        NOTIFY_EMAIL (needs the Mailer plugin configured)

pipeline {
  agent { label 'docker' }

  options {
    timestamps()
    disableConcurrentBuilds()          // the CI stack uses fixed loopback ports, and deploys are serialised anyway
    buildDiscarder(logRotator(numToKeepStr: '30', artifactNumToKeepStr: '10'))
    timeout(time: 150, unit: 'MINUTES')
    skipDefaultCheckout(true)
  }

  parameters {
    choice(name: 'DEPLOY_ENV', choices: ['auto', 'none', 'staging', 'production'],
           description: 'auto = by branch (develop -> staging, main/master -> production, anything else -> build+test only); none = never deploy')
    choice(name: 'DEPLOY_MODE', choices: ['auto', 'pull', 'build'],
           description: 'pull = server pulls images from the registry Jenkins pushed to; build = server builds from the uploaded source; auto = pull when REGISTRY_PREFIX is set, else build')
    booleanParam(name: 'RUN_FULL_E2E', defaultValue: false,
                 description: 'Also run the 7 demo workflows (tests/e2e -m demo) against a CI stack with 14-day history. Slow (~35 min). The A1-A20 acceptance file needs direct database access and only runs on the local stack.')
    booleanParam(name: 'SKIP_BACKUP', defaultValue: false, description: 'Skip the pre-deploy database backup (not recommended)')
  }

  environment {
    COMPOSE_DOCKER_CLI_BUILD = '1'
    DOCKER_BUILDKIT = '1'
  }

  stages {

    stage('Prepare') {
      steps {
        checkout scm
        script {
          def sha = sh(script: 'git rev-parse --short=8 HEAD', returnStdout: true).trim()
          env.IMAGE_TAG = "${sha}-${env.BUILD_NUMBER}"
          def branch = (env.BRANCH_NAME ?: env.GIT_BRANCH ?: '').replaceFirst('^origin/', '')
          def target = params.DEPLOY_ENV
          if (target == 'auto') {
            target = (branch in ['main', 'master']) ? 'production' : (branch == 'develop' ? 'staging' : 'none')
          }
          env.DEPLOY_TARGET = target
          def prefix = (env.REGISTRY_PREFIX ?: '').trim().replaceAll('/+$', '')
          env.IMAGE_PREFIX = prefix ?: 'discom'
          env.DEPLOY_MODE_EFFECTIVE = (params.DEPLOY_MODE == 'auto') ? (prefix ? 'pull' : 'build') : params.DEPLOY_MODE
          if (env.DEPLOY_MODE_EFFECTIVE == 'pull' && !prefix) { error('DEPLOY_MODE=pull needs REGISTRY_PREFIX (e.g. registry.example.com/discom)') }
          env.DEPLOY_USER_EFFECTIVE = env.DEPLOY_USER ?: 'deploy'
          env.DEPLOY_DIR_EFFECTIVE = env.DEPLOY_DIR ?: '/opt/discom'
          // values below end up inside shell command lines: accept only plain tokens
          if (!(env.IMAGE_TAG ==~ /^[A-Za-z0-9._-]+$/)) { error("unsafe image tag ${env.IMAGE_TAG}") }
          if (!(env.DEPLOY_USER_EFFECTIVE ==~ /^[a-z_][a-z0-9_-]*$/)) { error('unsafe DEPLOY_USER') }
          if (!(env.DEPLOY_DIR_EFFECTIVE ==~ /^\/[A-Za-z0-9._\/-]+$/)) { error('unsafe DEPLOY_DIR') }
          currentBuild.displayName = "#${env.BUILD_NUMBER} ${env.IMAGE_TAG} -> ${env.DEPLOY_TARGET}"
          echo "branch=${branch} tag=${env.IMAGE_TAG} target=${env.DEPLOY_TARGET} mode=${env.DEPLOY_MODE_EFFECTIVE} prefix=${env.IMAGE_PREFIX}"
        }
      }
    }

    stage('Validate') {
      parallel {
        stage('Compose file') {
          steps {
            sh '''
              set -eu
              docker compose version
              docker compose --env-file deploy/ci/ci.env config -q
              docker compose --env-file .env.example config -q
            '''
          }
        }
        stage('Scripts') {
          steps {
            sh '''
              set -eu
              for f in deploy/linux/*.sh deploy/postgres/init/*.sh; do bash -n "$f" && echo "syntax ok: $f"; done
              python3 -m py_compile deploy/ci/smoke.py && echo "syntax ok: deploy/ci/smoke.py"
              CR="$(printf '\\r')"      # POSIX (the sh step runs under dash on Debian/Ubuntu: no $'\\r')
              if grep -rIl "$CR" --include='*.sh' --include='Jenkinsfile' deploy Jenkinsfile 2>/dev/null | grep -q .; then
                echo "CRLF line endings found in scripts (check .gitattributes / core.autocrlf)"; exit 1
              fi
            '''
          }
        }
        stage('Secret scan') {
          steps {
            sh '''
              set -eu
              # fail the build if a private key or a real-looking .env was committed
              if git grep -nI -E -e '-----BEGIN (RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----' -- . ':!docs' ; then echo "private key committed"; exit 1; fi
              if git ls-files | grep -E '(^|/)\\.env$' ; then echo ".env committed"; exit 1; fi
              echo "no committed secrets found"
            '''
          }
        }
      }
    }

    stage('Build images') {
      steps {
        // NOTE: build args (map tiles, demo hints) are baked into the UI image — build with PRODUCTION values, not ci.env.
        withEnv(["IMAGE_PREFIX=${env.IMAGE_PREFIX}", "IMAGE_TAG=${env.IMAGE_TAG}"]) {
          sh '''
            set -eu
            docker compose build --pull
            docker images --format '{{.Repository}}:{{.Tag}}  {{.Size}}' | grep -F "${IMAGE_PREFIX}/" | grep -F ":${IMAGE_TAG}"
          '''
        }
      }
    }

    stage('CI stack smoke test') {
      steps {
        withEnv(["IMAGE_PREFIX=${env.IMAGE_PREFIX}", "IMAGE_TAG=${env.IMAGE_TAG}", "CI_PROJECT=discom-ci-${env.BUILD_NUMBER}"]) {
          sh '''
            set -eu
            # a real first-start bootstrap: empty DB -> alembic upgrade head -> seed -> simulator network -> master sync -> live telemetry
            docker compose -p "$CI_PROJECT" --env-file deploy/ci/ci.env up -d --wait --wait-timeout 1200
            python3 deploy/ci/smoke.py --env-file deploy/ci/ci.env \
              --main http://127.0.0.1:18000 --sim http://127.0.0.1:18001 \
              --main-ui http://127.0.0.1:13000 --sim-ui http://127.0.0.1:13001 --timeout 600
          '''
        }
      }
      post {
        always {
          withEnv(["IMAGE_PREFIX=${env.IMAGE_PREFIX}", "IMAGE_TAG=${env.IMAGE_TAG}", "CI_PROJECT=discom-ci-${env.BUILD_NUMBER}"]) {
            sh '''
              mkdir -p ci-artifacts
              docker compose -p "$CI_PROJECT" --env-file deploy/ci/ci.env ps > ci-artifacts/ci-stack-ps.txt 2>&1 || true
              docker compose -p "$CI_PROJECT" --env-file deploy/ci/ci.env logs --no-color --tail=500 > ci-artifacts/ci-stack-logs.txt 2>&1 || true
              docker compose -p "$CI_PROJECT" --env-file deploy/ci/ci.env down -v --remove-orphans || true
            '''
          }
          archiveArtifacts artifacts: 'ci-artifacts/**', allowEmptyArchive: true
        }
      }
    }

    stage('Full E2E (demos D1-D7)') {
      when { expression { params.RUN_FULL_E2E } }
      steps {
        withEnv(["IMAGE_PREFIX=${env.IMAGE_PREFIX}", "IMAGE_TAG=${env.IMAGE_TAG}", "E2E_PROJECT=discom-e2e-${env.BUILD_NUMBER}"]) {
          sh '''
            set -eu
            # same images, but with the full 14-day history so analytics/forecast demos have data (first start takes ~15 min)
            export INTEG_BACKFILL=true SIM_SEED_HISTORY_DAYS=14
            docker compose -p "$E2E_PROJECT" --env-file deploy/ci/ci.env up -d --wait --wait-timeout 1800
            python3 -m venv venv-e2e
            . venv-e2e/bin/activate
            pip install -q pytest pytest-timeout requests websocket-client paho-mqtt
            # wait for sync + the 14-day backfill (smoke waits for sync; give the backfill its time)
            python3 deploy/ci/smoke.py --env-file deploy/ci/ci.env --main http://127.0.0.1:18000 --sim http://127.0.0.1:18001 --quick --timeout 900
            sleep 900
            set -a; . deploy/ci/ci.env; set +a
            E2E_MAIN=http://127.0.0.1:18000 E2E_SIM=http://127.0.0.1:18001 \
              pytest tests/e2e -m demo -q --junitxml=ci-artifacts/e2e-demos.xml
          '''
        }
      }
      post {
        always {
          withEnv(["IMAGE_PREFIX=${env.IMAGE_PREFIX}", "IMAGE_TAG=${env.IMAGE_TAG}", "E2E_PROJECT=discom-e2e-${env.BUILD_NUMBER}"]) {
            sh '''
              mkdir -p ci-artifacts
              docker compose -p "$E2E_PROJECT" --env-file deploy/ci/ci.env logs --no-color --tail=800 > ci-artifacts/e2e-stack-logs.txt 2>&1 || true
              docker compose -p "$E2E_PROJECT" --env-file deploy/ci/ci.env down -v --remove-orphans || true
            '''
          }
          junit testResults: 'ci-artifacts/e2e-demos.xml', allowEmptyResults: true
          archiveArtifacts artifacts: 'ci-artifacts/**', allowEmptyArchive: true
        }
      }
    }

    stage('Push images') {
      when { expression { env.DEPLOY_TARGET != 'none' && env.DEPLOY_MODE_EFFECTIVE == 'pull' } }
      steps {
        withCredentials([usernamePassword(credentialsId: (env.REGISTRY_CREDENTIALS_ID ?: 'discom-registry'), usernameVariable: 'REG_USER', passwordVariable: 'REG_PASS')]) {
          withEnv(["IMAGE_PREFIX=${env.IMAGE_PREFIX}", "IMAGE_TAG=${env.IMAGE_TAG}"]) {
            sh '''
              set -eu
              # registry host = first path component when it looks like a host (has a dot/port or is localhost); otherwise Docker Hub
              FIRST="${IMAGE_PREFIX%%/*}"
              case "$FIRST" in *.*|*:*|localhost) REG_HOST="$FIRST" ;; *) REG_HOST="" ;; esac
              printf '%s' "$REG_PASS" | docker login $REG_HOST -u "$REG_USER" --password-stdin
              docker compose push main-backend main-frontend simulator-backend simulator-frontend
              docker logout $REG_HOST || true
            '''
          }
        }
      }
    }

    stage('Approve production') {
      when { expression { env.DEPLOY_TARGET == 'production' } }
      steps {
        timeout(time: 2, unit: 'HOURS') {
          input message: "Deploy ${env.IMAGE_TAG} to PRODUCTION (${env.DEPLOY_HOST_PRODUCTION ?: 'host not configured'})?",
                ok: 'Deploy to production',
                submitter: (env.PROD_APPROVERS ?: '')
        }
      }
    }

    stage('Deploy') {
      when { expression { env.DEPLOY_TARGET in ['staging', 'production'] } }
      steps {
        script {
          def isProd = (env.DEPLOY_TARGET == 'production')
          def host = isProd ? env.DEPLOY_HOST_PRODUCTION : env.DEPLOY_HOST_STAGING
          def cred = isProd ? (env.SSH_CREDENTIALS_PRODUCTION ?: 'discom-deploy-production') : (env.SSH_CREDENTIALS_STAGING ?: 'discom-deploy-staging')
          if (!host) { error("No host configured for ${env.DEPLOY_TARGET}: set DEPLOY_HOST_${env.DEPLOY_TARGET.toUpperCase()} in Jenkins environment variables") }
          if (!(host ==~ /^[A-Za-z0-9.-]+$/)) { error('unsafe deploy host name') }
          withEnv(["DEPLOY_HOST=${host}", "SKIP_BACKUP_FLAG=${params.SKIP_BACKUP ? '--skip-backup' : ''}"]) {
            sshagent(credentials: [cred]) {
              sh '''
                set -eu
                SSH="ssh -T -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=20 -o ServerAliveInterval=30 ${DEPLOY_USER_EFFECTIVE}@${DEPLOY_HOST}"
                REL="${DEPLOY_DIR_EFFECTIVE}/releases/${IMAGE_TAG}"
                echo "uploading release ${IMAGE_TAG} to ${DEPLOY_HOST}:${REL}"
                $SSH "mkdir -p '${REL}'"
                git archive --format=tar HEAD | $SSH "tar -x -C '${REL}'"
                # IMAGE_PREFIX is passed explicitly so the server always runs exactly the images Jenkins built/pushed
                $SSH "DISCOM_HOME='${DEPLOY_DIR_EFFECTIVE}' IMAGE_PREFIX='${IMAGE_PREFIX}' bash '${REL}/deploy/linux/deploy.sh' --tag '${IMAGE_TAG}' --mode '${DEPLOY_MODE_EFFECTIVE}' ${SKIP_BACKUP_FLAG}"
              '''
            }
          }
        }
      }
    }
  }

  post {
    always {
      sh 'docker image prune -f >/dev/null 2>&1 || true'
    }
    success {
      echo "Build ${env.IMAGE_TAG} OK (deploy target: ${env.DEPLOY_TARGET})"
      script { sendNotification("SUCCESS") }
    }
    failure {
      echo "Build ${env.IMAGE_TAG} FAILED — if the Deploy stage failed, deploy.sh already rolled the server back to the previous release (see the log above)."
      script { sendNotification("FAILURE") }
    }
  }
}

def sendNotification(String result) {
  if (!env.NOTIFY_EMAIL) { return }
  try {
    mail to: env.NOTIFY_EMAIL,
         subject: "[DISCOM] ${result}: ${env.JOB_NAME} #${env.BUILD_NUMBER} (${env.IMAGE_TAG ?: 'n/a'} -> ${env.DEPLOY_TARGET ?: 'n/a'})",
         body: "${result}\n${env.BUILD_URL}"
  } catch (err) {
    echo "notification failed (is the Mailer plugin configured?): ${err}"
  }
}
