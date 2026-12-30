-- Run once in phpMyAdmin with gitmergeguard selected.
-- The old unique user_id index allowed only one saved analysis per account.
ALTER TABLE `history`
    DROP INDEX `user_id`,
    MODIFY `id` INT(11) NOT NULL AUTO_INCREMENT,
    ADD COLUMN `report_json` LONGTEXT NULL,
    ADD INDEX `history_user_created_idx` (`user_id`, `created_at`);

-- Optional but recommended after checking that existing user emails are unique:
-- SELECT LOWER(email), COUNT(*) FROM `user` GROUP BY LOWER(email) HAVING COUNT(*) > 1;
-- ALTER TABLE `user` ADD UNIQUE KEY `user_email_unique` (`email`);
