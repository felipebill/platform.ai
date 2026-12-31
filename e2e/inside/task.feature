Feature: The path of a task inside the platform

  Scenario: A task goes through every part of the platform
    Given the platform is running in containers
    When a new task arrives
    Then the request is saved in Postgres
    And the task is published once in Kafka
    And a worker takes the task and records the run in Postgres
    And the run finishes with one pull request
    And no task is left waiting in Kafka
