<?php

namespace App\Services;

use App\Models\User;

class OrderReport
{
    public function lines(User $user): array
    {
        $orders = $user->orders;
        $lines = [];

        foreach ($orders as $order) {
            $lines[] = $order->total;
        }

        return $lines;
    }

    public function newest(User $user)
    {
        // Query-builder use keeps working with hasOne: must not be reported.
        return $user->orders()->latest()->first();
    }
}
