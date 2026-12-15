locals {
  repositories = ["inference-api", "claims-drift-job"]
}

resource "aws_ecr_repository" "this" {
  for_each = toset(local.repositories)

  name = "aws-ml-platform/${each.key}"

  # Immutable tags: a deployed tag always refers to the same image, so a
  # rollback really is a rollback.
  image_tag_mutability = "IMMUTABLE"

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "KMS"
  }
}

resource "aws_ecr_lifecycle_policy" "this" {
  for_each   = aws_ecr_repository.this
  repository = each.value.name

  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep the 30 most recent images"
      selection = {
        tagStatus   = "any"
        countType   = "imageCountMoreThan"
        countNumber = 30
      }
      action = { type = "expire" }
    }]
  })
}
