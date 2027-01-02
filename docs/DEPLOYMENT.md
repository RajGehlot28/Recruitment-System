# HireFlow on AWS

## What runs where

```
Browser --HTTPS--> one EC2 server (t4g.small, Mumbai) with a fixed IP address
                     Caddy -> frontend, backend -> agent, PostgreSQL
                   S3 bucket: resumes, nightly backups, releases
                   Parameter Store: secrets (encrypted)
```

Only the web ports (80 and 443) are open, there is no SSH port, and the server reaches AWS with
its own role, so no AWS keys are stored on it.

| Piece | Location |
|---|---|
| AWS resources | `deploy/aws/main.tf` (Terraform) |
| Containers and proxy | `deploy/server/docker-compose.yml`, `Caddyfile` |
| Deploy commands | `deploy/aws/deploy.py` |

## First-time setup

1. `terraform -chdir=deploy/aws init`, then `terraform -chdir=deploy/aws apply`.
2. At https://www.duckdns.org add a name and set its IP to the `ip_address` output.
3. Put `site_name = "your-name.duckdns.org"` in `deploy/aws/terraform.tfvars`, run `apply` again.
4. `deploy.py settings`, then `deploy.py release`.

## Public demo

The sign-in pages have a **Try as** button for each portal (recruiter, admin, interviewer and
candidate) beside the password form, for people who want to try HireFlow. Those visitors are
served by a second copy of the application with its own database and a made-up company, on the
same address: the proxy recognises them by their demo cookie. A password sign-in always reaches
the real application.

- Nothing can be changed, sent or looked up online. Visitors can read and ask the chatbot.
- It holds no real data and no email, calendar, sheet, meeting, storage or tracing credentials,
  and its database user cannot connect to the real database.
- Chat and ranking are limited to 20 an hour per visitor and 60 a day in total, because they use
  the same Gemini key as the real application (`DEMO_MESSAGES_PER_HOUR`, `DEMO_MESSAGES_PER_DAY`).
- It is rebuilt from nothing at every release and at 03:30 India time.
- It shares the server with the real application, so heavy use can slow both.

## Monthly cost

| Item | About |
|---|---|
| Server, switched on all month | $8.20 |
| Public IP address | $3.65 |
| 20 GB disk | $1.80 |
| Storage bucket | under $0.50 |
| **Total** | **about $14** |

On the free plan the account closes when its credits run out. Upgrade to the paid plan before
then to keep the application and its data.

## Everyday commands

Run from the project root after `aws login --region ap-south-1`.

```
backend\.venv\Scripts\python deploy\aws\deploy.py release        # put new code live
backend\.venv\Scripts\python deploy\aws\deploy.py settings       # after changing backend/.env
backend\.venv\Scripts\python deploy\aws\deploy.py backup-check   # back up and prove it restores
```

`settings` takes effect at the next `release`.

To save money while unused, stop the server in the EC2 console and start it again when needed.
The disk and the IP address are still charged (about $5.50) and the address does not change. A stopped server takes no
backups and sends no reminders.

Sign in to the server without SSH: EC2 console, select `hireflow`, Connect, Session Manager.

## Backups and recovery

- The database is copied to `s3://<bucket>/backups/` each night at 03:00 India time, kept 30 days.
- At most one day of data can be lost. Resume files are kept in S3 with 30 days of old versions.
- The disk survives if the server is deleted, and termination protection is on.

To rebuild after losing the server: remove termination protection if the old one still exists,
run `terraform apply`, upload the newest backup as `migration/hireflow_db.sql` (unzipped), then
run `deploy.py settings` and `deploy.py release`.

## Limits of this setup, and the path beyond it

This is the low-cost setup for light use, chosen over the recommended one. One server means an
outage until it is repaired, and no point-in-time recovery.

| Step | Adds | Effort for the current team |
|---|---|---|
| Alarms on server health and failed backups | You hear about problems | 1-2 days |
| Deploy from GitHub Actions after tests pass, with images in ECR | Repeatable releases, rollback | 3-5 days |
| Managed PostgreSQL (RDS) | Point-in-time recovery, managed patching; about $18 more a month | 2-3 days |
| Own domain, CloudFront with a web application firewall | Trusted address, attack filtering, server no longer exposed | 2-3 days |
| Staging copy and security review before real candidate volume | Safe changes | 1-2 weeks |
| Two servers behind a load balancer, Multi-AZ database | Survives a failure | 2-3 weeks |

Estimates assume part-time availability and include review and testing. The Backend & Cloud
engineer leads; the Full-Stack engineer covers release testing and reviews security changes; the
Frontend engineer checks the live pages after releases. There is no dedicated DevOps, security or
QA role, so those duties sit with these three.

Monthly upkeep: run `backup-check`, check the AWS bill, and redeploy to pick up image updates.
