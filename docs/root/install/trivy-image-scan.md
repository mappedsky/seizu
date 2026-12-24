# Container Image Scans

## Purpose

The `trivy_image_scan` activity scans container images for vulnerabilities with [Trivy](https://trivy.dev). A [workflow](workflows.html) query names the images, such as those cartography found in your registries, and a dedicated container downloads and scans each one. Later scans can check the package list of the last download, without the registry. The reports go to one location that you configure, where cartography can load them into the graph.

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
   - a volume at `/var/cache/trivy`, for Trivy's vulnerability database;
   - a volume with a size limit at `/tmp`, about 2 GB above `TRIVY_MAX_IMAGE_SIZE` (10 GB by default), for the image being scanned;
   - a network that reaches only [what it needs](https://github.com/mappedsky/seizu-trivy-worker#network-access), and not your databases or instance metadata.

   [Its README](https://github.com/mappedsky/seizu-trivy-worker#readme) lists every variable, the credentials for each kind of registry, and the AWS permissions.
2. If you change `TRIVY_TASK_QUEUE` or `TEMPORAL_NAMESPACE`, set the same value on Seizu's Temporal worker and the Trivy worker.
3. Leave `TEMPORAL_ENABLED_WORKFLOWS` empty, or include `trivy_image_scan`.

### Choosing the results location

There is one location for all scans, set on the worker. Workflows can't choose it, because the worker writes there with its own credentials.

| Location | Use it when |
|---|---|
| `s3://bucket/prefix` | You run on AWS, or on more than one host. Give the worker only `s3:PutObject` and `s3:GetObject` under that prefix, and set `TRIVY_RESULTS_S3_BUCKET_OWNER` to the bucket's account |
| An absolute path | Everything runs on one host, or your cluster has volumes that several pods can mount |

Each image digest has one report there, which the last scan to finish replaces. An image mirrored in several registries therefore has one report, not one for each. Use a prefix or directory for nothing else, and limit who can write to it: cartography believes what it finds there.

## Configuring a scan

1. Create a workflow with a time or watch trigger.
2. Add a `query` activity that returns a `details` map with an `image` for each image. For images cartography found in Amazon ECR:

   ```cypher
   MATCH (tag:AWSECRRepositoryImage)-[:IMAGE]->(image:Image)
   RETURN DISTINCT {image: tag.repo_uri + '@' + image.digest} AS details
   ```

   Or the images your Kubernetes containers run, on the platform of the node each runs on:

   ```cypher
   MATCH (c:KubernetesContainer)
   WHERE toLower(c.status_state) = 'running'
   RETURN DISTINCT {
     image: CASE WHEN c.status_image_sha IS NULL THEN c.image
       ELSE split(c.image, '@')[0] + '@' + c.status_image_sha END,
     platform: coalesce(c.os_normalized, 'linux') + '/' + c.architecture_normalized
   } AS details
   ```

3. In a second stage, add a `trivy_image_scan` activity with the query as its input. **Per-image timeout (minutes)** limits the download and scan of one image, and **Rescan after** and **Full scan after (hours)** say [when to scan an image again](#choosing-when-to-scan-an-image-again).

- **Name images by digest,** as above, if the graph has it. A tag can have moved since the container started, and the scan is of the image it stands for now.
- **Add `platform` for [multi-platform images](#multi-platform-images).**
- **Mind the row limits.** The query's **Max rows** and the scan's **Max result rows** are both 200 by default. The rest are dropped, and the run [ends as completed with errors](workflows.html#rows-over-the-limits). For more images, set `WORKFLOW_QUERY_MAX_ROWS`, the highest value either accepts, on both the web app and the Temporal worker. Then raise both fields. The rows must also fit in `WORKFLOW_RESULT_MAX_BYTES`, which holds about 6,000 images by default; split more than that between workflows. If you can't fit them all, [scan the ones that have waited longest first](#more-images-than-one-run-can-take).
- A failed image is recorded and the others continue. Once all have had a turn, the failed ones are tried again. If any still fail, the run ends as completed with errors.

The activity's output counts the images and their vulnerabilities, and lists each image with its status, digest, report and number of vulnerabilities by severity, failed images first. `images_from_sbom` counts the images scanned from their SBOM. A skipped image is listed, and counted, with the vulnerabilities of its last scan and its time in `scanned_at`. A list too long for one output is cut, and `images_omitted` says by how many; those images are still scanned, counted and reported.

### More images than one run can take

Rows over the limits are dropped, which the run [reports as an error](workflows.html#rows-over-the-limits), and a query without `ORDER BY` can return the same first ones at every run, so some images may never be scanned. Recently scanned images are skipped only after that, so they take up rows too. Sort the images by their last attempt, and the ones left out come first next time. This needs [graph sync](graph-sync.html)'s **Image scans** dataset; without it, every image looks never attempted:

```cypher
CALL () {
  MATCH (c:KubernetesContainer)
  WHERE toLower(c.status_state) = 'running'
  WITH DISTINCT c.status_image_sha AS digest, {
    image: CASE WHEN c.status_image_sha IS NULL THEN c.image
      ELSE split(c.image, '@')[0] + '@' + c.status_image_sha END,
    platform: coalesce(c.os_normalized, 'linux') + '/' + c.architecture_normalized
  } AS target
  UNWIND [target.image + ' ' + coalesce(target.platform, ''), digest] AS key
  RETURN key, target, null AS attempted
  UNION ALL
  MATCH (scan:SeizuTrivyImageScan)
  UNWIND [
    scan.image + ' ' + coalesce(scan.requested_platform, ''),
    CASE WHEN scan.scanned_at IS NOT NULL THEN scan.digest END
  ] AS key
  RETURN key, null AS target, scan.last_attempted_at AS attempted
}
WITH key, target, attempted
WHERE key IS NOT NULL
WITH key, collect(DISTINCT target) AS targets, max(attempted) AS attempted
UNWIND targets AS target
WITH target, max(attempted) AS attempted
ORDER BY coalesce(attempted, ''), target.image, target.platform
LIMIT 200
RETURN target AS details
```

- **Set `LIMIT` to the lower of the two row limits.**
- **Run it often enough.** 200 images an hour is at most 4,800 a day, and less if the scans take longer than that.
- **Sort by `last_attempted_at`, not `scanned_at`.** An image that always fails has no `scanned_at`, so it would come first every time.
- **Leave out registries you don't allow,** with a condition on `c.image`. An image named by tag that is refused for its registry, or whose registry doesn't answer, has no record, so it comes first at every run.
- **Match by name and platform, or by the digest of a completed scan.** One tag has an image for each platform, and each needs its own turn. Only a completed scan's digest is sure to be one platform's.
- **An image with several names is recorded under the latest one.** The others can look never attempted, and take a row at every run, though the image is skipped if it was scanned recently. So can all but one of several platforms that an image lacks, which share a record.
- **If several Seizu deployments share the graph,** count only the attempts of this one: match `(scan:SeizuTrivyImageScan {deployment_id: 'prod'})`, with your `SEIZU_DEPLOYMENT_ID`.
- On Neo4j before 5.23, write `CALL {` instead of `CALL () {`.

### Multi-platform images

Most public images are an index of several images, one for each platform. The Trivy worker scans one of them, because a container runs only one, and cartography attaches findings to the image of one platform. Reports, records and the `digest` in the output are that image's.

- **A row's `platform` chooses it,** as `os/architecture`, such as `linux/arm64`, or `linux/arm/v7` with a variant. A row for each platform scans each. It has no effect on an image that is for one platform only.
- **Without a `platform`,** the worker's `TRIVY_DEFAULT_PLATFORM` is scanned: `linux/amd64`, unless you change it. If the image has only one platform, that one is. A part of the `platform` that is `unknown` is the default's too.
- **A platform the image doesn't have is refused.** The error lists those it has.
- This needs Trivy worker `0.77.0.2` or later. An older one refuses every multi-platform image.

### Choosing when to scan an image again

New vulnerabilities are found in images that have not changed, so scan the images you use again and again, but not at every run. Seizu records each completed scan, and skips an image scanned within the last **Rescan after (hours)**.

- **Set it a few hours below the time between runs.** An image's scan finishes some time after its run starts, so with a daily run and 24 hours, each image would be scanned only every second day. The default is 20, for a daily run. For weekly scans, use about 160.
- **To spread the work out,** run the workflow more often than images need a new scan, such as every hour with 20. Each run then scans only new images and those that are due.
- **Any workflow's scan counts,** and so does one of the same digest in another registry. Each activity applies its own number of hours.
- **0 scans every image at every run.**
- **The Trivy worker must be running, even if every image is skipped.** Seizu asks it whether each skipped image may still be scanned, so an image from a registry you no longer allow is refused, and its earlier results are not shown.
- **Images named by tag are looked up at every run,** and skipped if the image the tag stands for was scanned recently. An older Trivy worker than `0.77.0.2` scans them in full every time. A failed or refused scan does not count as recent, so an image is tried again at every run until a scan completes. If its last completed scan is still recent, such as after a forced rescan fails, it is skipped until that one is due.

**Most of those scans don't download the image.** A full scan also saves the image's package list, an SBOM. Until **Full scan after (hours)** has passed since the last full scan, later scans match that list with the current vulnerabilities, which takes well under a second and doesn't contact the registry.

- **The default is 160,** for a full scan each week. One is still needed now and then, because a newer Trivy can detect packages that an older one missed.
- **0 scans every image in full.**
- **An image without a usable SBOM is scanned in full,** such as after the files are lost. If an SBOM can't be saved, the report still is, and the worker logs an error.
- This needs Trivy worker `0.77.0.1` or later. An older one scans in full every time.

SBOMs are kept beside the reports, as `.cdx` files that cartography ignores, unless you set `TRIVY_SBOM_LOCATION` on the worker. Limit who can write there: whoever can change an SBOM can hide vulnerabilities.

**Keep reports longer than the rescan time.** A skipped image gets no new report, and cartography removes the findings of an image whose report is gone. After you change `TRIVY_RESULTS_LOCATION`, or lose the reports, run the scan once with 0.

## Loading the results into the graph

Cartography's `trivy` module reads every report in the location, and attaches findings to images already in the graph.

1. Point the [cartography worker](cartography-sync.html) at the location:
   - **S3:** set `CARTOGRAPHY_TRIVY_SOURCE` on it to the same URL, ending with `/`, as in `s3://bucket/prefix/`. S3 matches by prefix, so without the slash `trivy` also matches `trivy-old/`. Give it `s3:ListBucket` on the bucket and `s3:GetObject` under the prefix, through its IAM role or its `CARTOGRAPHY_AWS_*` variables. This needs cartography worker `0.146.0.1` or later.
   - **A directory:** mount it at `/etc/cartography/reports/trivy`, read-only.
2. In a stage after the scan, add a `cartography_sync` activity with the `trivy` module.

Reports of images you no longer scan stay in the location. For S3, expire them with a lifecycle rule, well above the time between runs and the [rescan time](#choosing-when-to-scan-an-image-again), and SBOMs well above the time between full scans.

## Seeing when images were scanned

Cartography shows what a scan found, not when it ran, that it found nothing, or that it failed. With [graph sync](graph-sync.html), an admin can enable the **Image scans** dataset. It adds a `SeizuTrivyImageScan` node for each image, linked to the image. It has how the last attempt ended (completed, failed or refused) and when, and the times and number of vulnerabilities by severity of the last completed scan. [Examples](graph-sync.html#image-scans) find images whose scans fail, and images that were not scanned recently. A failed or refused image is included only if its digest is known, which a tag's is not if its registry is not allowed or did not answer. `reason` says why as a code. The error message stays in the workflow's result, and the locations of reports are not included.

## Why an image was not scanned

In the activity's output and in the graph, `reason` is one of these. The output's `error` has the details.

| `reason` | `status` | Meaning |
|---|---|---|
| `registry_not_allowed` | `refused` | The registry is not in `TRIVY_ALLOWED_REGISTRIES` |
| `platform_not_available` | `refused` | The image has none for the platform asked for |
| `invalid_reference` | `refused` | The query's `image` or `platform` is malformed |
| `image_too_large` | `refused` | Over `TRIVY_MAX_IMAGE_SIZE` |
| `report_too_large` | `refused` | Over `TRIVY_MAX_REPORT_SIZE` |
| `lookup_failed` | `failed` | The registry did not say which image the name stands for: it may not exist, need credentials or be unavailable |
| `timed_out` | `failed` | It took longer than the per-image timeout |
| `scan_failed` | `failed` | Anything else |

It is missing for images refused by a Trivy worker older than `0.77.0.2`, and for those not tried since you upgraded Seizu.

## Settings

On Seizu's **web service** and **Temporal worker**:

| Setting | Default | What it controls |
|---|---|---|
| `TRIVY_TASK_QUEUE` | `seizu-trivy` | The task queue the Trivy worker polls |
| `TRIVY_SCAN_TIMEOUT_SECONDS` | `900` | Default limit for one image |
| `TRIVY_RESCAN_AFTER_HOURS` | `20` | Default for how recent a scan must be to skip its image. `0` skips none, and `8760` is the most |
| `TRIVY_FULL_SCAN_AFTER_HOURS` | `160` | Default for how recent a full scan must be to scan an image from its SBOM. `0` scans every image in full, and `8760` is the most |
| `TRIVY_PARALLEL_SCANS` | `1` | Scans one activity hands out at once. Each worker runs one at a time, so set it to the number of workers |
| `TRIVY_QUEUE_WAIT_SECONDS` | `1800` | How long a scan waits for a free worker. The whole scan then fails |
| `TRIVY_SCAN_RETRY_ATTEMPTS` | `3` | Attempts for one image. Each comes after all others had their turn, with a growing wait. A refused image is never retried |

The worker's own settings are in [its README](https://github.com/mappedsky/seizu-trivy-worker#configuration).

## Security model

- **Credentials stay in the Trivy worker.** Seizu never receives them, and the worker receives none of Seizu's.
- **Only images in registries you list are scanned.** Trivy sends credentials to the registry an image names, so the worker checks every image against `TRIVY_ALLOWED_REGISTRIES` and refuses the rest.
- **That list does not limit connections.** A registry tells Trivy where to sign in and where to download layers. Limit what the worker can reach with an egress proxy, a network policy or a security group. [Its README](https://github.com/mappedsky/seizu-trivy-worker#network-access) lists the hosts it needs.
- **Workflow authors choose images only,** not Trivy's options, credentials or where reports go.
- **Images are untrusted.** Give the worker read access to registries, write access to the results, read and write access to SBOMs, and nothing more.
- **Permissions:** creating and editing workflows needs `scheduled_queries:write`.

## Troubleshooting

| Symptom | What to check |
|---|---|
| `no Trivy worker picked up a scan` | A Trivy worker is running, and `TRIVY_TASK_QUEUE`, `TEMPORAL_ADDRESS` and `TEMPORAL_NAMESPACE` match on both sides. If workers are busy, raise `TRIVY_QUEUE_WAIT_SECONDS` or run more of them |
| `is not in a registry this Trivy worker may scan` | `TRIVY_ALLOWED_REGISTRIES` on the Trivy worker |
| The Trivy worker stops with `is a local name or a private address` | Name the registry or database mirror by a DNS name with a certificate. Trivy would use plain HTTP for `localhost` or a private IP address |
| `this is a multi-platform image` | The Trivy worker is older than `0.77.0.2`, or Seizu is older than the worker. Upgrade it |
| `this multi-platform image has none for …` | The row's `platform`, or `TRIVY_DEFAULT_PLATFORM` on the Trivy worker. The error lists the platforms the image has |
| `could not look up the image` | The image exists, and the worker's credentials for its registry. Docker Hub limits downloads without an account |
| Graph sync shows fewer images than were scanned | Images in several registries, or named by several tags, have one node for each digest. Failed or refused images whose digest is not known have none: see the workflow's result |
| `exceeds maximum allowed size`, or `Trivy's report is …MB` | `TRIVY_MAX_IMAGE_SIZE` or `TRIVY_MAX_REPORT_SIZE` on the Trivy worker, and the size of its `/tmp` |
| `is not a container image reference` | The query's `image`. It has no `https://`, and a digest is `@sha256:` and 64 characters |
| `The input has no rows to scan` | The query returns each row as a map named `details` |
| `the Trivy worker cannot write to its …` | The worker's access to `TRIVY_RESULTS_LOCATION`. A directory must be writable by uid 10001 |
| `Trivy exited 1: … UNAUTHORIZED` | The worker's credentials for that registry |
| Images are `skipped`, or scanned only every other run | They were scanned less than **Rescan after (hours)** ago. Lower it, or use 0 to scan them all |
| `images_from_sbom` stays 0 | The worker is older than `0.77.0.1`, can't read or write `TRIVY_SBOM_LOCATION` (its log says so), or **Full scan after (hours)** is 0 or has passed |
| Findings disappeared from the graph | The reports of skipped images are gone from the results location. Run the scan once with **Rescan after (hours)** at 0, and keep reports for longer |
| The scan works, but the graph has no findings | The images are in the graph as `Image` nodes, which cartography loads from registries and not from Kubernetes, and cartography's `trivy` module reads the same location (`CARTOGRAPHY_TRIVY_SOURCE`) |

## Local development

`make up` starts the published worker image as `seizu-trivy-worker`. It may scan public images from Docker Hub, GitHub and Amazon ECR Public, and writes to a volume that the cartography worker reads. It is on a network with Temporal and the local S3 server but not the databases; the network does not restrict it otherwise, so it can still reach the internet and ports published on your machine. Its `/tmp` is in memory, so images over 2 GB are refused; raise `TRIVY_MAX_IMAGE_SIZE` and `TRIVY_TMP_SIZE` together to scan them. For private registries, set `TRIVY_ALLOWED_REGISTRIES` in `.env` and put the credentials in `.compose/trivy/worker.env`.

To send the reports through S3 instead, run `make s3_enable && make down && make up`. It starts a local S3 server ([moto](https://docs.getmoto.org)) and points both workers at the same bucket. It keeps reports in memory, so after a restart scan once with **Rescan after (hours)** at 0. It accepts any credentials, so it does not test IAM permissions. While it is on, don't run cartography's `aws` module: its S3 calls go to the local server too. `make s3_disable` goes back to the volume.

To try a local build of the worker's repository, set `TRIVY_WORKER_IMAGE` in `.env`.
