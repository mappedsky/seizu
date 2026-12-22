# Container Image Scans

## Purpose

The `trivy_image_scan` activity scans container images for vulnerabilities with [Trivy](https://trivy.dev). A [workflow](workflows.html) query names the images, such as those cartography found in your registries, and a dedicated container downloads and scans each one. Its reports go to one location that you configure, where cartography can load them into the graph.

## Architecture

```
workflow ── query ──> images ── trivy_image_scan activity ──> Temporal server
                                                                   │
                                                                   ▼
                                                         seizu-temporal-worker
                                                    (seizu-trivy-worker-plugin:
                                                     orchestration, no credentials)
                                                                   │ task queue: seizu-trivy
                                                                   ▼
                                                           seizu-trivy-worker
                                                    (Trivy and registry credentials)
                                                                   │
                                                                   ▼
                                                      S3 or a directory ──> cartography
```

| Part | Comes from | Version |
|---|---|---|
| The activity and its workflow | [seizu-trivy-worker-plugin](https://github.com/mappedsky/seizu-trivy-worker-plugin), a [workflow plugin](../dev/workflow-plugins.html) | Included in Seizu's image and package |
| Trivy and the worker | [seizu-trivy-worker](https://github.com/mappedsky/seizu-trivy-worker), published as `ghcr.io/mappedsky/seizu-trivy-worker` | The Trivy release, such as `0.77.0`. Upgrade it whenever you like |

## Setting it up

1. Run the worker next to Seizu's Temporal worker, with:
   - `TEMPORAL_ADDRESS`;
   - `TRIVY_ALLOWED_REGISTRIES`: the registries whose images may be scanned;
   - `TRIVY_RESULTS_LOCATION`: where reports go;
   - credentials to read from those registries, and to write to that location;
   - a volume at `/var/cache/trivy`, for Trivy's vulnerability database.

   [Its README](https://github.com/mappedsky/seizu-trivy-worker#readme) lists every variable, the credentials for each kind of registry, and the AWS permissions.
2. If you change `TRIVY_TASK_QUEUE` or `TEMPORAL_NAMESPACE`, set the same value on Seizu's Temporal worker and the Trivy worker.
3. Leave `TEMPORAL_ENABLED_WORKFLOWS` empty, or include `trivy_image_scan`.

### Choosing the results location

There is one location for all scans, set on the worker. Workflows can't choose it, because the worker writes there with its own credentials.

| Location | Use it when |
|---|---|
| `s3://bucket/prefix` | You run on AWS, or on more than one host. Give the worker only `s3:PutObject` under that prefix, and set `TRIVY_RESULTS_S3_BUCKET_OWNER` to the bucket's account |
| An absolute path | Everything runs on one host, or your cluster has volumes that several pods can mount |

Each image has one report there, which the next scan replaces. Use a prefix or directory for nothing else, and limit who can write to it: cartography believes what it finds there.

## Configuring a scan

1. Create a workflow with a time or watch trigger.
2. Add a `query` activity that returns a `details` map with an `image` for each image. For images cartography found in Amazon ECR:

   ```cypher
   MATCH (tag:AWSECRRepositoryImage)-[:IMAGE]->(image:Image)
   RETURN DISTINCT {image: tag.repo_uri + '@' + image.digest} AS details
   ```

3. In a second stage, add a `trivy_image_scan` activity with the query as its input. **Per-image timeout (minutes)** limits the download and scan of one image.

- **Name images by digest,** as above. The tag of a multi-platform image resolves to the digest of the whole set, which cartography can't match to an image, and only its `linux/amd64` image is scanned.
- **Mind the row limits.** A query returns at most `WORKFLOW_QUERY_MAX_ROWS` rows, and the activity's **Max result rows** defaults to `TEMPORAL_WORKFLOW_MAX_RESULT_ROWS`. Both settings are 200 by default, and the rest are dropped. Raise both for more images. The rows must also fit in `WORKFLOW_RESULT_MAX_BYTES`, which holds about 6,000 images by default; split more than that between workflows.
- A failed image is recorded and the others continue. Once all have had a turn, the failed ones are tried again. If any still fail, the run ends as completed with errors.

The activity's output counts the images and their vulnerabilities, and lists each image with its status, digest, report and number of vulnerabilities by severity, failed images first. A list too long for one output is cut, and `images_omitted` says by how many; those images are still scanned, counted and reported.

## Loading the results into the graph

Cartography's `trivy` module reads every report in the location, and attaches findings to images already in the graph.

1. Point the [cartography worker](cartography-sync.html) at the location:
   - **S3:** set `CARTOGRAPHY_TRIVY_SOURCE` on it to the same URL, ending with `/`, as in `s3://bucket/prefix/`. S3 matches by prefix, so without the slash `trivy` also matches `trivy-old/`. Give it `s3:ListBucket` on the bucket and `s3:GetObject` under the prefix, through its IAM role or its `CARTOGRAPHY_AWS_*` variables. This needs cartography worker `0.146.0.1` or later.
   - **A directory:** mount it at `/etc/cartography/reports/trivy`, read-only.
2. In a stage after the scan, add a `cartography_sync` activity with the `trivy` module.

Reports of images you no longer scan stay in the location. For S3, expire them with a lifecycle rule, well above the time between scans.

## Settings

On Seizu's **web service** and **Temporal worker**:

| Setting | Default | What it controls |
|---|---|---|
| `TRIVY_TASK_QUEUE` | `seizu-trivy` | The task queue the Trivy worker polls |
| `TRIVY_SCAN_TIMEOUT_SECONDS` | `900` | Default limit for one image |
| `TRIVY_PARALLEL_SCANS` | `1` | Scans one activity hands out at once. Each worker runs one at a time, so set it to the number of workers |
| `TRIVY_QUEUE_WAIT_SECONDS` | `1800` | How long a scan waits for a free worker. The whole scan then fails |
| `TRIVY_SCAN_RETRY_ATTEMPTS` | `3` | Attempts for one image. Each comes after all others had their turn, with a growing wait. A refused image is never retried |

The worker's own settings are in [its README](https://github.com/mappedsky/seizu-trivy-worker#configuration).

## Security model

- **Credentials stay in the Trivy worker.** Seizu never receives them, and the worker receives none of Seizu's.
- **Only registries you list are contacted.** Trivy sends credentials to the registry an image names, so the worker checks every image against `TRIVY_ALLOWED_REGISTRIES` and refuses the rest.
- **Workflow authors choose images only,** not Trivy's options, credentials or where reports go.
- **Images are untrusted.** Give the worker read access to registries, write access to the results, and nothing more.
- **Permissions:** creating and editing workflows needs `scheduled_queries:write`.

## Troubleshooting

| Symptom | What to check |
|---|---|
| `no Trivy worker picked up a scan` | A Trivy worker is running, and `TRIVY_TASK_QUEUE`, `TEMPORAL_ADDRESS` and `TEMPORAL_NAMESPACE` match on both sides. If workers are busy, raise `TRIVY_QUEUE_WAIT_SECONDS` or run more of them |
| `is not in a registry this Trivy worker may scan` | `TRIVY_ALLOWED_REGISTRIES` on the Trivy worker |
| `is not a container image reference` | The query's `image`. It has no `https://`, and a digest is `@sha256:` and 64 characters |
| `The input has no rows to scan` | The query returns each row as a map named `details` |
| `the Trivy worker cannot write to its …` | The worker's access to `TRIVY_RESULTS_LOCATION`. A directory must be writable by uid 10001 |
| `Trivy exited 1: … UNAUTHORIZED` | The worker's credentials for that registry |
| The scan works, but the graph has no findings | Images are named by digest, are in the graph, and cartography's `trivy` module reads the same location (`CARTOGRAPHY_TRIVY_SOURCE`) |

## Local development

`make up` starts the published worker image as `seizu-trivy-worker`. It may scan public images from Docker Hub, GitHub and Amazon ECR Public, and writes to a volume that the cartography worker reads. For private registries, set `TRIVY_ALLOWED_REGISTRIES` in `.env` and put the credentials in `.compose/trivy/worker.env`.

To send the reports through S3 instead, run `make s3_enable && make down && make up`. It starts a local S3 server ([moto](https://docs.getmoto.org)) and points both workers at the same bucket. It keeps reports in memory and accepts any credentials, so it does not test IAM permissions. While it is on, don't run cartography's `aws` module: its S3 calls go to the local server too. `make s3_disable` goes back to the volume.

To try a local build of the worker's repository, set `TRIVY_WORKER_IMAGE` in `.env`.
